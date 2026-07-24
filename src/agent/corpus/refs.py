"""Reference extraction: doc-ID and requirement-ID mentions in body text.

Two ID namespaces carry the traceability graph:
  doc IDs         VVPR-P01-081, ECR-577, 3P-P01-28 ...
  requirement IDs PRD1.9, SRS-1.7, RSK_R230, TM-1.7 ...

Extraction is overlapping-safe (lookahead capture) because IDs appear
concatenated in table cells, e.g. 'RSK_R230PRD20.9'.
"""

from __future__ import annotations

import re

DOC_ID = (
    r"(?:3P|BOM|DHF|DMR|DR|ECR|ESF|IFU|MEMO|PLN|QSR|RSK|TRA|VVAM|VVPR|QSP|QSF|MWI|WI|EDE)"
    r"[- ]?(?:P0[01]|SWV|MX1)?-?(?:\d{2,3}|MX1)"
)
REQ_ID = r"(?:PRD\d+\.\d+|SRS-?\d+\.\d+|RSK_R\d+|TM-?\d+\.\d+|UN\d+|IFU\.\d+)"

ANY_ID_LOOKAHEAD = re.compile(rf"(?=\b({DOC_ID}|{REQ_ID}))")
REQ_ID_FULL = re.compile(rf"^{REQ_ID}$")


def is_requirement_id(rid: str) -> bool:
    return bool(REQ_ID_FULL.match(rid))


def extract_ids(text: str) -> list[str]:
    """All doc/requirement IDs in text, overlapping-safe, dash-normalized."""
    out = []
    for m in ANY_ID_LOOKAHEAD.finditer(text):
        rid = re.sub(r"\s+", "-", m.group(1))
        out.append(re.sub(r"-{2,}", "-", rid))
    return out
