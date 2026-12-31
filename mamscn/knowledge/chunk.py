"""Split documents into retrievable sections.

Chunking on markdown headings rather than on a fixed character count. A
runbook's "Checks" section is a unit of meaning; cutting it at 500 characters
would put half the checks in one chunk and half in another, and retrieval
would return whichever half matched the query wording.

Each chunk carries its heading path, so a retrieved fragment can be cited as
"Elevated interface errors > Checks" rather than as an anonymous excerpt.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .documents import SourceDocument

_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*$")

# A section longer than this is split on paragraph boundaries. Roughly 4
# characters per token, so ~375 tokens.
MAX_CHUNK_CHARS = 1500
# Below this a section is folded into the next one rather than indexed alone;
# a bare heading retrieves nothing useful.
MIN_CHUNK_CHARS = 80


@dataclass
class Chunk:
    doc_id: str
    ordinal: int
    heading: str | None
    heading_path: str
    content: str

    @property
    def token_estimate(self) -> int:
        return max(1, len(self.content) // 4)


def _split_long(text: str, limit: int = MAX_CHUNK_CHARS) -> list[str]:
    """Split on blank lines, never mid-paragraph."""
    if len(text) <= limit:
        return [text]
    parts: list[str] = []
    current = ""
    for paragraph in text.split("\n\n"):
        candidate = f"{current}\n\n{paragraph}" if current else paragraph
        if len(candidate) > limit and current:
            parts.append(current.strip())
            current = paragraph
        else:
            current = candidate
    if current.strip():
        parts.append(current.strip())
    return parts


def chunk_document(doc: SourceDocument) -> list[Chunk]:
    sections: list[tuple[list[str], list[str]]] = []
    stack: list[str] = []
    body: list[str] = []
    heading_path: list[str] = []

    def flush() -> None:
        if body and "".join(body).strip():
            sections.append((list(heading_path), list(body)))
        body.clear()

    for line in doc.body.splitlines():
        match = _HEADING.match(line)
        if not match:
            body.append(line)
            continue
        flush()
        level, text = len(match.group(1)), match.group(2).strip()
        stack = stack[: level - 1]
        while len(stack) < level - 1:
            stack.append("")
        stack.append(text)
        heading_path = [h for h in stack if h]

    flush()

    chunks: list[Chunk] = []
    pending = ""
    pending_path: list[str] = []

    for path, lines in sections:
        text = "\n".join(lines).strip()
        if not text:
            continue
        if pending:
            text = f"{pending}\n\n{text}"
            path = pending_path or path
            pending, pending_path = "", []
        # Too short to stand alone: carry it into the next section.
        if len(text) < MIN_CHUNK_CHARS:
            pending, pending_path = text, path
            continue
        for piece in _split_long(text):
            chunks.append(Chunk(
                doc_id=doc.doc_id,
                ordinal=len(chunks),
                heading=path[-1] if path else None,
                heading_path=" > ".join(path) if path else doc.title,
                content=piece,
            ))

    if pending:
        chunks.append(Chunk(
            doc_id=doc.doc_id,
            ordinal=len(chunks),
            heading=pending_path[-1] if pending_path else None,
            heading_path=" > ".join(pending_path) if pending_path else doc.title,
            content=pending,
        ))
    return chunks
