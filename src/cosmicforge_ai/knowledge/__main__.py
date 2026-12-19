"""Command line for the knowledge base.

    python -m cosmicforge_ai.knowledge collections
    python -m cosmicforge_ai.knowledge ingest --collection karryam-help docs/help/karryam
    python -m cosmicforge_ai.knowledge list [--collection karryam-help]
    python -m cosmicforge_ai.knowledge search "how long do refunds take" --product karryam
    python -m cosmicforge_ai.knowledge search "what is cosmicforge" --public
    python -m cosmicforge_ai.knowledge remove --collection karryam-help --uri refunds.md

``ingest`` takes Markdown or text files and folders (searched recursively). A file's
title is its first ``# heading``, else its name; its id in the collection is its
path relative to the folder given (or its name). Uses DATABASE_URL and, when set,
EMBEDDING_BASE_URL (else keyword search only).
"""

import argparse
import asyncio
import io
import sys
from pathlib import Path

import httpx

from cosmicforge_ai import knowledge
from cosmicforge_ai.database.engine import create_engine
from cosmicforge_ai.database.session import create_session_factory
from cosmicforge_ai.models.gateway import EmbeddingModel
from cosmicforge_ai.models.router import build_embedder
from cosmicforge_ai.shared.config.settings import get_settings

SUFFIXES = {".md", ".markdown", ".txt"}


def main(argv: list[str] | None = None) -> int:
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(prog="python -m cosmicforge_ai.knowledge")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("collections", help="list configured collections")

    ingest = commands.add_parser("ingest", help="add or update documents")
    ingest.add_argument("--collection", required=True)
    ingest.add_argument("paths", nargs="+", type=Path)

    listing = commands.add_parser("list", help="list indexed documents")
    listing.add_argument("--collection", default=None)

    search = commands.add_parser("search", help="try a search as a user would")
    search.add_argument("text")
    who = search.add_mutually_exclusive_group(required=True)
    who.add_argument("--product", help="as a signed-in user of this product")
    who.add_argument("--public", action="store_true", help="as the public brain")
    search.add_argument("--limit", type=int, default=4)

    remove = commands.add_parser("remove", help="delete one document")
    remove.add_argument("--collection", required=True)
    remove.add_argument("--uri", required=True)

    args = parser.parse_args(argv)
    if args.command == "collections":
        for c in knowledge.collections().values():
            print(
                f"{c.id:<24} product={c.product:<10} class={c.data_class.value:<16} {c.description}"
            )
        return 0
    return asyncio.run(_run(args))


async def _run(args: argparse.Namespace) -> int:
    settings = get_settings()
    engine = create_engine(settings)
    db = create_session_factory(engine)
    async with httpx.AsyncClient() as http:
        embedder = build_embedder(settings, http)
        try:
            if args.command == "ingest":
                return await _ingest(db, embedder, args.collection, args.paths)
            if args.command == "list":
                for doc in await knowledge.documents(db, args.collection):
                    vectors = "vectors" if doc.embedded else "keywords only"
                    print(
                        f"{doc.collection:<24} {doc.source_uri:<40} "
                        f"{doc.chunks:>3} passages  {vectors}"
                    )
                return 0
            if args.command == "search":
                scope = (
                    knowledge.public_scope()
                    if args.public
                    else knowledge.product_scope(args.product)
                )
                vector = (await embedder.embed([args.text], "query"))[0] if embedder else None
                found = await knowledge.search(
                    db,
                    scope,
                    args.text,
                    query_vector=vector,
                    embedding_model=embedder.model if embedder else None,
                    limit=args.limit,
                    max_distance=settings.knowledge_max_distance,
                )
                for n, p in enumerate(found, start=1):
                    print(f"[k{n}] {p.collection}/{p.source_uri} - {p.heading}\n    {p.text[:300]}")
                if not found:
                    print("Nothing found.")
                return 0
            removed = await knowledge.remove(db, args.collection, args.uri)
            print("Removed." if removed else "No such document.")
            return 0 if removed else 1
        finally:
            await engine.dispose()


async def _ingest(
    db: knowledge.Db,
    embedder: EmbeddingModel | None,
    collection_id: str,
    paths: list[Path],
) -> int:
    collection = knowledge.collections().get(collection_id)
    if collection is None:
        print(f"No collection {collection_id!r} in {knowledge.COLLECTIONS_FILE}", file=sys.stderr)
        return 2
    files = [(base, f) for base in paths for f in _files(base)]
    if not files:
        print("No .md or .txt files found.", file=sys.stderr)
        return 2
    if embedder is None:
        print("EMBEDDING_BASE_URL is not set: indexing for keyword search only.")
    for base, file in files:
        text = file.read_text(encoding="utf-8")
        uri = file.relative_to(base).as_posix() if base.is_dir() else file.name
        try:
            result = await knowledge.ingest(
                db, embedder, collection, title=_title(text, file), source_uri=uri, text=text
            )
        except knowledge.KnowledgeError as exc:
            print(f"  skip {uri}: {exc}")
            continue
        print(f"  {result.status:<9} {uri} ({result.chunks} passages)")
    return 0


def _files(path: Path) -> list[Path]:
    if path.is_file():
        return [path] if path.suffix.lower() in SUFFIXES else []
    return sorted(p for p in path.rglob("*") if p.is_file() and p.suffix.lower() in SUFFIXES)


def _title(text: str, file: Path) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return file.stem.replace("-", " ").replace("_", " ").strip().capitalize()


if __name__ == "__main__":
    sys.exit(main())
