"""Parse source documents: frontmatter, redaction, content hash.

Deliberately dependency-free (no YAML library): the frontmatter this corpus
uses is flat key/value with the occasional list, and a hand-rolled reader
keeps ingest runnable without another install.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_FRONTMATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)

# Anything matching these never reaches the index or the model. Retrieved text
# is untrusted input, and a leaked community string is worse in a prompt than
# in a file.
_REDACTIONS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?i)\b(community[\s_-]?string|community)\s*[:=]\s*\S+"),
     r"\1: [REDACTED]"),
    (re.compile(r"(?i)\b(password|passwd|secret|token|api[\s_-]?key)\s*[:=]\s*\S+"),
     r"\1: [REDACTED]"),
    (re.compile(r"(?i)\b(authpass|privpass|snmpv3[\s_-]?auth)\s*[:=]\s*\S+"),
     r"\1: [REDACTED]"),
]


@dataclass
class SourceDocument:
    doc_id: str
    title: str
    kind: str
    source_path: str
    body: str
    content_hash: str
    device_type: str = "generic"
    vendor: str = "any"
    scope: str = "lab"
    status: str = "synthetic"
    revision: int = 1
    detectors: list[str] = field(default_factory=list)
    attributes: dict[str, Any] = field(default_factory=dict)


def _parse_scalar(raw: str) -> Any:
    raw = raw.strip()
    if raw.startswith("[") and raw.endswith("]"):
        inner = raw[1:-1].strip()
        if not inner:
            return []
        return [item.strip().strip("'\"") for item in inner.split(",")]
    if raw.startswith(("'", '"')) and raw.endswith(("'", '"')) and len(raw) > 1:
        return raw[1:-1]
    if raw.isdigit():
        return int(raw)
    return raw


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    match = _FRONTMATTER.match(text)
    if not match:
        return {}, text
    meta: dict[str, Any] = {}
    for line in match.group(1).splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, _, value = line.partition(":")
        meta[key.strip()] = _parse_scalar(value)
    return meta, text[match.end():]


def redact(text: str) -> str:
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text


def load_document(path: Path, kind: str | None = None) -> SourceDocument:
    raw = path.read_text(encoding="utf-8")
    meta, body = parse_frontmatter(raw)
    body = redact(body).strip()

    doc_id = str(meta.get("doc_id") or path.stem)
    # Match the directory name, not an exact part: the folder is "incidents".
    in_incidents = any(part.lower().startswith("incident") for part in path.parts[:-1])
    inferred_kind = kind or ("incident" if in_incidents else "runbook")

    known = {
        "doc_id", "title", "kind", "device_type", "vendor",
        "scope", "status", "revision", "detectors",
    }
    detectors = meta.get("detectors") or []
    if isinstance(detectors, str):
        detectors = [detectors]

    return SourceDocument(
        doc_id=doc_id,
        title=str(meta.get("title") or path.stem.replace("-", " ").title()),
        kind=str(meta.get("kind") or inferred_kind),
        source_path=path.as_posix(),
        body=body,
        # Hash of the redacted body plus metadata: an edit to either is a change.
        content_hash=hashlib.sha256(
            (body + repr(sorted(meta.items()))).encode("utf-8")
        ).hexdigest(),
        device_type=str(meta.get("device_type") or "generic"),
        vendor=str(meta.get("vendor") or "any"),
        scope=str(meta.get("scope") or "lab"),
        status=str(meta.get("status") or "synthetic"),
        revision=int(meta.get("revision") or 1),
        detectors=[str(d) for d in detectors],
        attributes={k: v for k, v in meta.items() if k not in known},
    )


def discover(root: Path) -> list[Path]:
    """Every markdown file under root, except the corpus README."""
    return sorted(
        p for p in root.rglob("*.md")
        if p.is_file() and p.name.lower() != "readme.md"
    )
