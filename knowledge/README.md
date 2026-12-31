# Knowledge base

Source documents for phase-3 retrieval. Ingested by
`python -m mamscn.knowledge.ingest knowledge/`.

**Everything here is synthetic lab documentation.** It was written against the
detector semantics in `mamscn/detection/`, to give the retrieval pipeline a
corpus to be built and measured against. None of it is approved operational
procedure, and none of it describes a real network or a real outage.

Two consequences worth keeping in mind:

- Replace these with your organization's real runbooks before the output is
  used to make an operational decision.
- A retrieval score measured on this corpus partly measures how well documents
  written from the detectors match those same detectors. Report Recall@K here
  as a pipeline check, not as evidence that retrieval works on real material.

Each file carries YAML frontmatter. `status: synthetic` is what marks a
document as not-approved; the ingest pipeline preserves it, and retrieval can
filter on it.
