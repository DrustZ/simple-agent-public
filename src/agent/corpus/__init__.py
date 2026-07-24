"""Corpus layer: ingestion, catalog, and search over the MedAI QMS corpus.

Three-layer representation (docs/design/02-architecture.md ADR-1):
  raw DOCX  -> source of truth
  rows      -> canonical search representation (coords + merge context)
  markdown  -> human/LLM/grep-readable projection
"""

from agent.corpus.store import CorpusStore

__all__ = ["CorpusStore"]
