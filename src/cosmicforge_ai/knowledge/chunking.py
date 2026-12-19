"""Split a document into passages small enough to retrieve and quote.

Markdown headings start a new passage and are kept as the passage's heading, so a
passage read on its own still says what it is about. Long sections are split on
paragraph, then sentence boundaries.
"""

import re
from dataclasses import dataclass

MAX_CHARS = 1_200
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


@dataclass(frozen=True)
class Chunk:
    heading: str
    text: str


def chunk(text: str, title: str, max_chars: int = MAX_CHARS) -> list[Chunk]:
    chunks: list[Chunk] = []
    heading = title
    section: list[str] = []

    def flush() -> None:
        body = "\n".join(section).strip()
        section.clear()
        if body:
            chunks.extend(Chunk(heading, part) for part in _split(body, max_chars))

    for line in text.replace("\r\n", "\n").split("\n"):
        match = HEADING.match(line)
        if match:
            flush()
            heading = match.group(2).strip()[:300]
        else:
            section.append(line)
    flush()
    return chunks


def _split(body: str, max_chars: int) -> list[str]:
    if len(body) <= max_chars:
        return [body]
    parts: list[str] = []
    current = ""
    for piece in _pieces(body, max_chars):
        if current and len(current) + 2 + len(piece) > max_chars:
            parts.append(current)
            current = piece
        else:
            current = f"{current}\n\n{piece}" if current else piece
    if current:
        parts.append(current)
    return parts


def _pieces(body: str, max_chars: int) -> list[str]:
    """Paragraphs; a paragraph that is still too long becomes sentences, then slices."""
    pieces: list[str] = []
    for paragraph in (p.strip() for p in re.split(r"\n\s*\n", body)):
        if not paragraph:
            continue
        if len(paragraph) <= max_chars:
            pieces.append(paragraph)
            continue
        for sentence in SENTENCE_END.split(paragraph):
            pieces.extend(sentence[i : i + max_chars] for i in range(0, len(sentence), max_chars))
    return pieces
