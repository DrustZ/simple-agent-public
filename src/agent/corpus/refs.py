"""Reference extraction: doc-ID and requirement-ID mentions in body text.

Two ID namespaces carry the traceability graph:
  doc IDs         VVPR-P01-081, ECR-577, 3P-P01-28 ...
  requirement IDs PRD1.9, SRS-1.7, RSK_R230, TM-1.7 ...

Extraction is overlapping-safe (lookahead capture) because IDs appear
concatenated in table cells ('RSK_R230PRD20.9'), and tolerant to spaced
variants ('RSK R230', 'PRD 20.9') which are canonicalized AT INGEST so the
graph never depends on query-time repair.
"""

from __future__ import annotations

import re

DOC_ID = (
    r"(?:3P|BOM|DHF|DMR|DR|ECR|ESF|IFU|MEMO|PLN|QSR|RSK|TRA|VVAM|VVPR|QSP|QSF|MWI|WI|EDE)"
    r"[- ]?(?:P0[01]|SWV|MX1)?-?(?:\d{2,3}|MX1)"
)
# canonical AND spaced/dashed variants; canonicalized by extract_ids()
REQ_ID = (
    r"(?:PRD ?\d+\.\d+|SRS ?-? ?\d+\.\d+|RSK[ _-]?R ?\d+|TM ?-? ?\d+\.\d+"
    r"|UN\d+|IFU\.\d+)"
)

# (?<![A-Za-z]) instead of \b: word boundaries never fire between two adjacent
# word chars, so '\b' would miss the second ID in 'RSK_R230PRD20.9'.
ANY_ID_LOOKAHEAD = re.compile(rf"(?<![A-Za-z])(?=({DOC_ID}|{REQ_ID}))")
REQ_ID_CANONICAL = re.compile(
    r"^(?:PRD\d+\.\d+|SRS-?\d+\.\d+|RSK_R\d+|TM-?\d+\.\d+|UN\d+|IFU\.\d+)$")

_REQ_REPAIRS = [
    (re.compile(r"^RSK[\s_-]*R[\s_-]*(\d+)$", re.I), "RSK_R{}"),
    (re.compile(r"^PRD[\s_-]*(\d+\.\d+)$", re.I), "PRD{}"),
    (re.compile(r"^SRS[\s_-]*(\d+\.\d+)$", re.I), "SRS-{}"),
    (re.compile(r"^TM[\s_-]*(\d+\.\d+)$", re.I), "TM-{}"),
]


def is_requirement_id(rid: str) -> bool:
    return bool(REQ_ID_CANONICAL.match(rid))


def canonical_req_id(text: str) -> str | None:
    """Repair spaced/dashed requirement-ID variants ('RSK R230' -> 'RSK_R230')."""
    t = text.strip()
    for pat, fmt in _REQ_REPAIRS:
        m = pat.match(t)
        if m:
            return fmt.format(m.group(1))
    return None


def extract_ids(text: str) -> list[tuple[str, str]]:
    """All (canonical_id, raw_match) pairs in text, overlapping-safe."""
    out = []
    for m in ANY_ID_LOOKAHEAD.finditer(text):
        raw = m.group(1)
        canon = canonical_req_id(raw)
        if canon is None:
            canon = re.sub(r"-{2,}", "-", re.sub(r"\s+", "-", raw))
        out.append((canon, raw))
    return out
