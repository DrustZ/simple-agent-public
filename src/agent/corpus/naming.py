"""Tolerant filename grammar, ID normalization, and type aliases.

The filename is the richest metadata source in this corpus: doc ID, revision,
and obsolete/signed status exist ONLY in filenames (never in body text).
Grammar and verified variants: docs/design/03-implementation.md §1.2.
"""

from __future__ import annotations

import re

FILENAME_RE = re.compile(
    r"^(?P<type>3P|BOM|DHF|DMR|DR|ECR|ESF|IFU|MEMO|PLN|QSR|RSK|TRA|VVAM|VVPR)"
    r"(?:-(?P<proj>P01|SWV))?"
    r"-?\s*(?P<num>\d{2,3}|MX1)"
    r"\s*-?\s*"
    r"(?P<title>.*?)"
    r"\s*_(?P<rev>[A-Z])"
    r"(?P<dup>\(1\))?"
    r"(?P<suffix>(?:[-_ ]+(?:[Ss]igned|[Oo]bsolete))?)"
    r"\.docx$"
)

SW_VERSION_RE = re.compile(r"\bv(\d+)\.(\d+)\.(\d+)(?:-(alpha|beta))?\b")
PRE_RANK = {"alpha": 0, "beta": 1, None: 2}

# Known typo'd references found in document bodies (see corpus forensics).
TYPO_MAP = {
    "MEMO-MX1-665": "MEMO-P01-665",
    "DHF-P01-008": "DHF-008",
    "MEMO-P01-625-": "MEMO-P01-625",
}

# Query-word aliases for document types (used by list_documents / resolve).
TYPE_ALIASES = {
    "BOM": ["bill of materials", "bom", "assembly", "component list"],
    "VVPR": ["verification protocol", "test protocol", "verification test",
             "validation protocol", "v&v protocol", "vvpr"],
    "VVAM": ["trace matrix", "acceptance matrix", "traceability matrix", "vvam"],
    "RSK": ["risk", "risk analysis", "risk assessment", "hazard", "fmea", "urra"],
    "ECR": ["engineering change request", "change request", "ecr"],
    "PLN": ["plan", "pln"],
    "MEMO": ["memo", "memorandum"],
    "DHF": ["design history file", "dhf"],
    "DMR": ["device master record", "dmr"],
    "DR": ["design review record", "design inputs"],
    "IFU": ["instructions for use", "ifu", "user manual"],
    "3P": ["third-party report", "third party report", "external test report"],
    "QSR": ["quality system record", "nonconformance", "capa"],
    "ESF": ["engineering specification", "esf"],
    "TRA": ["training guide", "tra"],
}


def parse_filename(name: str) -> dict | None:
    """Parse one corpus filename into structured metadata; None if unparseable."""
    m = FILENAME_RE.match(name)
    if not m:
        return None
    g = m.groupdict()
    doc_id = g["type"] + (f"-{g['proj']}" if g["proj"] else "") + f"-{g['num']}"
    suffix = (g["suffix"] or "").lower()
    sw = SW_VERSION_RE.search(g["title"])
    return {
        "doc_id": doc_id,
        "doc_type": g["type"],
        "proj": g["proj"],
        "num": g["num"],
        "title": g["title"].strip(),
        "revision": g["rev"],
        "duplicate": bool(g["dup"]),
        "file_status": "obsolete" if "obsolete" in suffix else "not_marked_obsolete",
        "signed": "signed" in suffix,
        "sw_version": sw.group(0) if sw else None,
    }


def sw_key(v: str) -> tuple:
    """Sortable key for title-embedded software versions (alpha < beta < final)."""
    m = SW_VERSION_RE.search(v)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), PRE_RANK[m.group(4)])


def normalize_ref(ref: str) -> str:
    """Normalize a cited/typed doc reference toward catalog doc_id form."""
    r = re.sub(r"\s+", "-", ref.strip().upper())
    r = re.sub(r"-{2,}", "-", r).strip("-")
    return TYPO_MAP.get(r, r)


_PUNCT_RE = re.compile(r"[^a-z0-9 ]+")


def normalize_title(text: str) -> str:
    """Casefold + strip punctuation the way filenames do ('&', '/', ',' dropped)."""
    return re.sub(r"\s+", " ", _PUNCT_RE.sub(" ", text.lower())).strip()
