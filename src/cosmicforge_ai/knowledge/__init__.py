"""(C13) Knowledge: documents the assistant looks up before it answers.

- ``ingest`` splits a document into passages, embeds them (when an embedding route
  is configured) and stores them in PostgreSQL with pgvector. Re-ingesting the
  same source replaces it; an unchanged source is skipped.
- ``search`` is hybrid: keyword matches (PostgreSQL full-text) and vector matches
  are merged by reciprocal rank. Without an embedding route it is keyword-only.
- Every search is scoped: one tenant, the data classes the caller may see
  (``policy.allowed``), and for signed-in users only ``core`` plus their own product.

Collections are configured in ``configs/knowledge/collections.yaml``.
"""

import hashlib
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from uuid import uuid4

import yaml
from sqlalchemy import ColumnElement, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cosmicforge_ai import policy
from cosmicforge_ai.knowledge.chunking import chunk
from cosmicforge_ai.knowledge.models import ChunkRow, DocumentRow
from cosmicforge_ai.knowledge.search_terms import tsquery
from cosmicforge_ai.models.gateway import EmbeddingModel
from cosmicforge_ai.policy import DataClass, Use

COLLECTIONS_FILE = (
    Path(__file__).resolve().parents[3] / "configs" / "knowledge" / "collections.yaml"
)
DEFAULT_TENANT = "cosmicforge"
CORE = "core"  # knowledge shared by every product
CANDIDATES = 20  # per search method, before merging
RRF_K = 60  # reciprocal rank fusion constant (the usual value)
EMBED_BATCH = 32

Db = async_sessionmaker[AsyncSession]


class KnowledgeError(Exception):
    pass


@dataclass(frozen=True)
class Collection:
    id: str
    product: str
    data_class: DataClass
    description: str = ""
    tenant: str = DEFAULT_TENANT


@dataclass(frozen=True)
class Scope:
    """What one search may see."""

    tenant: str
    data_classes: frozenset[DataClass]
    products: tuple[str, ...] | None = None  # None: any product


@dataclass(frozen=True)
class Passage:
    chunk_id: int
    collection: str
    product: str
    title: str
    heading: str
    source_uri: str
    text: str


@dataclass(frozen=True)
class Ingested:
    document_id: str
    status: str  # "added", "updated" or "unchanged"
    chunks: int


@dataclass(frozen=True)
class DocumentInfo:
    collection: str
    title: str
    source_uri: str
    chunks: int
    embedded: bool


def visible_classes(use: Use) -> frozenset[DataClass]:
    return frozenset(c for c in DataClass if policy.allowed(c, use))


def public_scope(tenant: str = DEFAULT_TENANT) -> Scope:
    """For anyone, signed in or not: public material of every product."""
    return Scope(tenant, visible_classes(Use.ANSWER_ANYONE))


def product_scope(product: str, tenant: str = DEFAULT_TENANT) -> Scope:
    """For a signed-in user of ``product``: shared core material and that product's own."""
    return Scope(tenant, visible_classes(Use.ANSWER_PRODUCT_USER), (CORE, product))


@cache
def collections(path: Path = COLLECTIONS_FILE) -> dict[str, Collection]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    found: dict[str, Collection] = {}
    for item in data.get("collections", []):
        found[item["id"]] = Collection(
            id=item["id"],
            product=item["product"],
            data_class=DataClass(item["data_class"]),
            description=item.get("description", ""),
            tenant=item.get("tenant", DEFAULT_TENANT),
        )
    return found


async def ingest(
    db: Db,
    embedder: EmbeddingModel | None,
    collection: Collection,
    *,
    title: str,
    source_uri: str,
    text: str,
) -> Ingested:
    if not policy.allowed(collection.data_class, Use.KNOWLEDGE_INDEX):
        raise KnowledgeError(
            f"{collection.data_class.value} data may not be stored in the knowledge base."
        )
    digest = hashlib.sha256(f"{title}\n{text}".encode()).hexdigest()
    chunks = chunk(text, title)
    if not chunks:
        raise KnowledgeError(f"{source_uri} has no text to index.")

    async with db() as session:
        existing = await session.scalar(
            select(DocumentRow).where(
                DocumentRow.collection == collection.id, DocumentRow.source_uri == source_uri
            )
        )
        embedded = (
            await session.scalar(
                select(func.count())
                .select_from(ChunkRow)
                .where(ChunkRow.document_id == existing.id, ChunkRow.embedding.is_not(None))
            )
            if existing
            else 0
        )
    wants_vectors = embedder is not None
    if existing and existing.content_sha256 == digest and bool(embedded) == wants_vectors:
        return Ingested(existing.id, "unchanged", existing.chunk_count)

    vectors: list[list[float] | None] = [None] * len(chunks)
    if embedder is not None:
        texts = [f"{c.heading}\n{c.text}" for c in chunks]
        vectors = []
        for start in range(0, len(texts), EMBED_BATCH):
            vectors.extend(await embedder.embed(texts[start : start + EMBED_BATCH], "passage"))

    document_id = str(uuid4())
    async with db() as session, session.begin():
        if existing:
            await session.execute(delete(DocumentRow).where(DocumentRow.id == existing.id))
        session.add(
            DocumentRow(
                id=document_id,
                collection=collection.id,
                tenant=collection.tenant,
                product=collection.product,
                data_class=collection.data_class.value,
                title=title[:300],
                source_uri=source_uri[:1000],
                content_sha256=digest,
                chunk_count=len(chunks),
            )
        )
        await session.flush()
        session.add_all(
            ChunkRow(
                document_id=document_id,
                collection=collection.id,
                tenant=collection.tenant,
                product=collection.product,
                data_class=collection.data_class.value,
                position=position,
                heading=part.heading[:300],
                text=part.text,
                embedding=vector,
                embedding_model=embedder.model if embedder and vector is not None else None,
            )
            for position, (part, vector) in enumerate(zip(chunks, vectors, strict=True))
        )
    return Ingested(document_id, "updated" if existing else "added", len(chunks))


async def search(
    db: Db,
    scope: Scope,
    text: str,
    *,
    query_vector: list[float] | None = None,
    embedding_model: str | None = None,
    limit: int = 4,
    max_distance: float | None = None,
) -> list[Passage]:
    """The best passages for ``text`` that ``scope`` may see, best first."""
    if limit <= 0 or not scope.data_classes:
        return []
    filters: list[ColumnElement[bool]] = [
        ChunkRow.tenant == scope.tenant,
        ChunkRow.data_class.in_(sorted(c.value for c in scope.data_classes)),
    ]
    if scope.products is not None:
        filters.append(ChunkRow.product.in_(scope.products))

    scores: dict[int, float] = {}

    def add(ids: list[int]) -> None:
        for rank, chunk_id in enumerate(ids):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (RRF_K + rank + 1)

    async with db() as session:
        words = tsquery(text)
        if words:
            query = func.to_tsquery("simple", words)
            add(
                list(
                    await session.scalars(
                        select(ChunkRow.id)
                        .where(*filters, ChunkRow.terms.op("@@")(query))
                        .order_by(func.ts_rank_cd(ChunkRow.terms, query).desc(), ChunkRow.id)
                        .limit(CANDIDATES)
                    )
                )
            )
        if query_vector is not None and embedding_model:
            distance = ChunkRow.embedding.cosine_distance(query_vector)
            vector_query = select(ChunkRow.id).where(
                *filters, ChunkRow.embedding_model == embedding_model
            )
            if max_distance is not None:
                vector_query = vector_query.where(distance <= max_distance)
            add(list(await session.scalars(vector_query.order_by(distance).limit(CANDIDATES))))

        best = sorted(scores, key=lambda chunk_id: (-scores[chunk_id], chunk_id))[:limit]
        if not best:
            return []
        rows = await session.execute(
            select(ChunkRow, DocumentRow.title, DocumentRow.source_uri)
            .join(DocumentRow, DocumentRow.id == ChunkRow.document_id)
            .where(ChunkRow.id.in_(best))
        )
        by_id = {
            row.id: Passage(
                chunk_id=row.id,
                collection=row.collection,
                product=row.product,
                title=title,
                heading=row.heading,
                source_uri=source_uri,
                text=row.text,
            )
            for row, title, source_uri in rows
        }
    return [by_id[chunk_id] for chunk_id in best if chunk_id in by_id]


async def documents(db: Db, collection: str | None = None) -> list[DocumentInfo]:
    embedded = (
        select(func.count())
        .select_from(ChunkRow)
        .where(ChunkRow.document_id == DocumentRow.id, ChunkRow.embedding.is_not(None))
        .scalar_subquery()
    )
    query = select(DocumentRow, embedded).order_by(DocumentRow.collection, DocumentRow.source_uri)
    if collection:
        query = query.where(DocumentRow.collection == collection)
    async with db() as session:
        rows = await session.execute(query)
        return [
            DocumentInfo(d.collection, d.title, d.source_uri, d.chunk_count, bool(count))
            for d, count in rows
        ]


async def remove(db: Db, collection: str, source_uri: str) -> bool:
    async with db() as session, session.begin():
        result = await session.execute(
            delete(DocumentRow)
            .where(DocumentRow.collection == collection, DocumentRow.source_uri == source_uri)
            .returning(DocumentRow.id)
        )
        return result.first() is not None
