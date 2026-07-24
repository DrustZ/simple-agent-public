"""Tier 2 — R1–R7 acceptance matrix against the retrieval layer. No LLM.

Each test encodes: query -> expected (doc_id, rev) / evidence rows / forbidden
results / metric. Held-out paraphrase, typo, and no-answer cases included to
avoid overfitting to the known trap queries.
"""

from __future__ import annotations


# ------------------------------------------------------------ R1 known-item

def test_r1_bom_disambiguation(store):
    """'Find the BOM' matches two families; both must surface with resolution."""
    r = store.list(doc_type="bill of materials")
    by_id = {i["doc_id"]: i for i in r["items"]}
    assert {"BOM-055", "BOM-079", "BOM-101"} <= set(by_id)
    assert by_id["BOM-055"]["resolution_state"] == "ambiguous"          # E/F/G
    assert by_id["BOM-079"]["preferred_rev"] == "M"                     # sw_version
    assert by_id["BOM-101"]["preferred_rev"] == "A"


def test_r1_typo_tolerance(store):
    """Held-out typo: 'verifcation plan' must still hit the V&V plan, preferred C."""
    r = store.resolve("verifcation plan MX1")
    top2 = [c["doc_id"] for c in r["candidates"][:2]]
    assert "PLN-P01-065" in top2                                        # MRR@2
    res = store.rollups["PLN-P01-065"]["resolution"]
    assert res["preferred_rev"] == "C"       # never the A-Obsolete revision


def test_r1_known_item_miss_is_provable(store):
    """No 510(k) summary file exists — resolve must miss, and the evidence trail
    must live in body text (search), not in a hallucinated catalog hit."""
    r = store.resolve("510(k) summary")
    assert r["found"] is False
    hits = store.search("K241567", mode="exact")
    assert {h["doc_id"] for h in hits["items"]} & {"MEMO-P01-859", "DHF-008"}


# ------------------------------------------------------------ R2 exploratory

def test_r2_risk_survey_exhaustive(store):
    """Survey = catalog set (incl. title-only matches like the Risk Mgmt Plan),
    with all-obsolete lineages disclosed, empties excluded."""
    r = store.list(title_query="risk")
    ids = {i["doc_id"] for i in r["items"]}
    assert {"RSK-P01-013", "RSK-P01-016", "RSK-P01-017", "RSK-P01-020",
            "PLN-P01-063"} <= ids
    assert set(r["excluded_by_default"]["all_obsolete_ids"]) >= {
        "RSK-P01-010", "RSK-P01-011", "RSK-P01-012"}
    assert r["is_exhaustive"] is True


def test_r2_swv_population_separable(store):
    """VVPR-SWV are manufacturing-tooling validations, not device V&V —
    the catalog must keep the populations distinguishable."""
    r = store.list(doc_type="VVPR", include_all=True)
    projs = {i["doc_id"].split("-")[1] for i in r["items"]}
    assert {"P01", "SWV"} <= projs


# --------------------------------------------------- R3 compliance cross-ref

def test_r3_dhf_snapshot_completeness(store):
    """DHF-008's references anti-joined against the catalog: dangling refs are
    the deterministic 'snapshot completeness' answer (NOT a regulatory verdict)."""
    r = store.trace("DHF-008", direction="out")
    dangling = set(r["outgoing_dangling"])
    assert len(dangling) >= 5
    assert "3P-P01-26" in dangling            # missing third-party safety report


def test_r3_regulatory_literal_is_findable_and_obsolete(store):
    """'21 CFR 820.30' appears in exactly one doc, whose only rev is Obsolete —
    the system must find it and must expose its status."""
    r = store.search("21 CFR 820.30", mode="exact", include_obsolete=True)
    assert r["total"] >= 1
    assert all(i["doc_id"] == "PLN-P01-058" and i["status"] == "obsolete"
               for i in r["items"])
    # and with the default obsolete filter, it is honestly absent:
    assert store.search("21 CFR 820.30", mode="exact")["total"] == 0


# ------------------------------------------- R4 extraction & synthesis

def test_r4_action_items_all_four_reviews(store):
    """'All open design review action items' spans four review records whose
    filenames never say 'Design Review' — anchor search must find every one."""
    r = store.search("SUMMARY OF ACTION ITEMS", mode="exact")
    docs = {i["doc_id"] for i in r["items"]}
    while r["next_cursor"]:
        r = store.search("SUMMARY OF ACTION ITEMS", mode="exact",
                         cursor=r["next_cursor"])
        docs |= {i["doc_id"] for i in r["items"]}
    assert {"MEMO-P01-625", "MEMO-P01-663", "MEMO-P01-706", "MEMO-P01-773"} <= docs


def test_r4_row_integral_extraction(store):
    """Acceptance-criteria rows must come back with Req-ID and criteria in ONE
    row (locator-addressed), not shredded across chunks."""
    hits = store.search("Pass Criteria", mode="exact", doc_type="VVPR")
    assert hits["total"] > 0
    h = hits["items"][0]
    assert h["citation"]["locator"].startswith(("t:", "s:"))
    got = store.read(h["doc_id"], rev=h["rev"], locator=h["citation"]["locator"]
                     .rsplit(":r:", 1)[0] if h["citation"]["locator"].startswith("t:")
                     else h["citation"]["locator"])
    assert got["items"], "locator must be readable"


# --------------------------------------------------- R5 revision tracking

def test_r5_rev_c_to_d_recovered_from_history(store):
    """THE trap: no Rev C or D file exists, both surviving revs are obsolete —
    yet the C->D delta must be answerable from revision-history rows."""
    r = store.revision_history("RSK-P01-010")
    assert r["resolution"]["state"] == "all_obsolete"
    assert {"B", "C", "D"} <= set(r["revisions_only_in_history"])
    d = next(h for h in r["history_rows"] if h["rev"] == "D")
    assert "DFMEA" in d["description"]
    assert "ECR-570" in d["refs"]
    c = next(h for h in r["history_rows"] if h["rev"] == "C")
    assert "ECR-444" in c["refs"]


def test_r5_ecr_status_from_catalog(store):
    """'Show me all ECRs and their status' — status lives in filenames only."""
    r = store.list(doc_type="ECR", include_all=True)
    assert all(i["status"] == "not_marked_obsolete" and i["signed"]
               for i in r["items"])


# ------------------------------------------------- R6 cross-doc analysis

def test_r6_leakage_trace_chain(store):
    """Risk -> requirement-ID -> trace matrix -> third-party report, with the
    dangling primary report (3P-P01-28) surfaced, not papered over."""
    inc = store.trace("RSK_R230")["incoming"]
    citing = {e["from_doc"] for e in inc}
    assert {"RSK-P01-013", "VVAM-P01-004"} <= citing
    t = store.trace("3P-P01-28")
    assert t["target"]["kind"] == "DANGLING"
    assert len(t["incoming"]) >= 3            # widely cited yet absent
    assert store.rollups["3P-P01-33"]["resolution"]["state"] == \
        "preferred_with_evidence"             # the report that DOES exist


def test_r6_dangling_edges_flagged_in_outgoing(store):
    r = store.trace("RSK-P01-013", direction="out")
    dang = set(r["outgoing_dangling"])
    assert "3P-P01-28" in dang


# ------------------------------------------------------ R7 enumeration

def test_r7_ecr_exact_count_and_set(store):
    r = store.list(doc_type="ECR")
    assert r["counts"] == {"physical_files": 3, "non_empty_revisions": 3,
                           "logical_ids": 3, "preferred_ids": 3}
    assert {i["doc_id"] for i in r["items"]} == {"ECR-577", "ECR-587", "ECR-593"}
    assert r["is_exhaustive"] is True


def test_r7_vvpr_four_count_semantics(store):
    """An unqualified 'number of protocols' is wrong no matter what — all four
    semantics must be available and correct."""
    c = store.list(doc_type="VVPR")["counts"]
    assert (c["physical_files"], c["non_empty_revisions"],
            c["logical_ids"], c["preferred_ids"]) == (93, 74, 91, 72)


def test_r7_search_never_pretends_exhaustive(store):
    """Paginated search discloses totals and exhaustiveness."""
    r = store.search("IEC 60601")
    assert r["total"] > len(r["items"])
    assert r["is_exhaustive"] is False and r["next_cursor"]


# ------------------------------------------------------ citation contract

def test_citation_records_resolve(store):
    """Every emitted citation must have a valid locator + reproducible span."""
    hits = store.search("dielectric and leakage", mode="bm25")
    assert hits["items"]
    for h in hits["items"][:5]:
        c = h["citation"]
        assert c["corpus_version"] == store.corpus_version
        assert store.locator_valid(c), c["locator"]
        assert c["content_hash"].startswith("sha1:")


def test_citation_invalid_locator_rejected(store):
    fake = {"doc_id": "ECR-577", "rev": "A", "locator": "t:99:r:12345"}
    assert store.locator_valid(fake) is False
    fake2 = {"doc_id": "NOPE-001", "rev": "A", "locator": "b:0"}
    assert store.locator_valid(fake2) is False


# ------------------------------------------------------ agent tool surface

def test_tool_surface_pinned():
    """Pin exactly which corpus tools the agent exposes (no LLM call)."""
    from agent.tools import CORE_TOOLS
    assert {t.name for t in CORE_TOOLS} == {
        "list_documents", "search_corpus", "read_passages",
        "get_revision_history", "trace_references"}
