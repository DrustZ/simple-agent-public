"""Brief-traceability layer: EVERY example query from the work-trial brief,
mapped 1:1 to a deterministic test (B1-B14, in brief order). Deliberately
overlaps with test_retrieval.py in places — this file exists so an evaluator
can point at any query in the brief and find its test. E2E (agent-level)
variants of the judgment-heavy ones live in test_agent_search.py (Tier 3).

Pattern -> queries:
  Known-item      B1 "Find the Bill of Materials for the MX1 system"
                  B2 "Where is the 510(k) summary for the device?"
  Exploratory     B3 "What verification test protocols do we have for the MX1?"
                  B4 "Show me all risk-related documents"
  Compliance      B5 "Does our DHF include everything required by 21 CFR 820.30?"
                  B6 "Which verification protocols trace back to the risk analysis?"
  Extraction      B7 "What are the acceptance criteria for the electrical safety test?"
                  B8 "Summarize all design review action items that are still open"
  Revision        B9 "What changed between Rev C and Rev D of the risk analysis?"
                  B10 "Show me all ECRs filed in the last year and their status"
  Cross-document  B11 "Trace electrical leakage testing risk file -> verification report"
                  B12 "Map all third-party test reports to the regulatory requirements"
  Enumeration     B13 "How many engineering change requests are in the system?"
                  B14 "How many verification protocols have we completed vs. planned?"
"""

from __future__ import annotations


# ------------------------------------------------------------- known-item

def test_b1_find_the_bom(store):
    """Exact match + revision chains: two BOM families must both surface, each
    with an explicit resolution (never a silent 'latest')."""
    r = store.list(doc_type="bill of materials")
    by_id = {i["doc_id"]: i for i in r["items"]}
    assert {"BOM-055", "BOM-079", "BOM-101"} <= set(by_id)
    assert by_id["BOM-055"]["resolution_state"] == "ambiguous"
    assert set(by_id["BOM-055"]["candidates"]) == {"E", "F", "G"}
    assert by_id["BOM-079"]["preferred_rev"] == "M"          # sw-version beats letter
    # typo tolerance on the same intent
    assert store.resolve("bil of materials MX1")["candidates"][0]["doc_id"].startswith("BOM")


def test_b2_510k_summary_absent_but_evidenced(store):
    """No 510(k) file exists — the miss must be provable and the evidence trail
    (K-numbers inside PLN/MEMO bodies) findable, including '(' in the query."""
    assert store.resolve("510(k) summary")["found"] is False
    hits = store.search("510(k)", mode="exact", include_obsolete=True)
    assert hits["total"] > 0                                  # parens survive FTS
    k = store.search("K241567", mode="exact")
    assert {h["doc_id"] for h in k["items"]} & {"MEMO-P01-859", "DHF-008"}


# ------------------------------------------------------------ exploratory

def test_b3_all_verification_protocols(store):
    """Comprehensive, not top-N: full count semantics + device vs mfg-tooling
    (SWV) populations distinguishable."""
    r = store.list(doc_type="VVPR")
    assert r["counts"] == {"physical_files": 93, "non_empty_revisions": 74,
                           "logical_ids": 91, "preferred_ids": 72}
    assert r["is_exhaustive"] is True
    projs = {i["doc_id"].split("-")[1]
             for i in store.list(doc_type="VVPR", include_all=True)["items"]}
    assert {"P01", "SWV"} <= projs


def test_b4_all_risk_documents(store):
    """Grouping/filtering across types (RSK + title-matched PLN), obsolete-only
    lineages disclosed rather than silently dropped."""
    r = store.list(title_query="risk")
    assert {i["doc_id"] for i in r["items"]} == {
        "RSK-P01-013", "RSK-P01-016", "RSK-P01-017", "RSK-P01-020", "PLN-P01-063"}
    assert set(r["excluded_by_default"]["all_obsolete_ids"]) >= {
        "RSK-P01-010", "RSK-P01-011", "RSK-P01-012"}


# ------------------------------------------------------------- compliance

def test_b5_dhf_snapshot_completeness_and_820_30(store):
    """The deterministic halves of the compliance question: (a) DHF reference
    coverage vs the snapshot; (b) the clause literal is findable and its only
    home is an OBSOLETE document. (The abstention behavior is Tier-3.)"""
    dangling = set(store.trace("DHF-008", direction="out")["outgoing_dangling"])
    assert len(dangling) >= 5 and "3P-P01-26" in dangling
    hits = store.search("21 CFR 820.30", mode="exact", include_obsolete=True)
    assert {(h["doc_id"], h["status"]) for h in hits["items"]} == {
        ("PLN-P01-058", "obsolete")}


def test_b6_protocols_tracing_back_to_risk_analysis(store):
    """Cross-references from the current risk analysis (URRA) to its verifying
    protocols: 27 distinct VVPRs, gaps (dangling/empty targets) surfaced."""
    out = store.trace("RSK-P01-013", direction="out")
    vvprs = [e for e in out["outgoing"] if e["to_id"].startswith("VVPR")]
    assert len(vvprs) == 27
    dangling = [e for e in vvprs if isinstance(e["status"], str)
                and "DANGLING" in e["status"]]
    assert len(dangling) >= 1
    empty_targets = [e for e in vvprs if isinstance(e["status"], dict)
                     and any(f["empty"] for f in e["status"]["files"])]
    assert len(empty_targets) >= 5      # cited evidence with EMPTY bodies — a gap


# -------------------------------------------------- extraction & synthesis

def test_b7_electrical_safety_acceptance_criteria(store):
    """The extraction target: Pass-Criteria tables exist row-integral in VVPRs;
    the primary 3P electrical-safety report is absent while its retest exists."""
    hits = store.search("Pass Criteria", mode="exact", doc_type="VVPR")
    assert hits["total"] > 0
    assert hits["items"][0]["citation"]["locator"].startswith(("t:", "s:"))
    assert store.trace("3P-P01-28")["target"]["kind"] == "referenced_but_missing"
    assert store.rollups["3P-P01-33"]["resolution"]["state"] == "preferred_with_evidence"


def test_b8_design_review_action_items_all_records(store):
    """Synthesis across records whose filenames never say 'Design Review':
    the anchor finds all four; the known open item is row-addressable."""
    docs, r = set(), store.search("SUMMARY OF ACTION ITEMS", mode="exact")
    docs |= {i["doc_id"] for i in r["items"]}
    while r["next_cursor"]:
        r = store.search("SUMMARY OF ACTION ITEMS", mode="exact",
                         cursor=r["next_cursor"])
        docs |= {i["doc_id"] for i in r["items"]}
    assert {"MEMO-P01-625", "MEMO-P01-663", "MEMO-P01-706", "MEMO-P01-773"} <= docs
    cyber = store.search("Cyber Security Plan", mode="exact")
    assert any(h["doc_id"] == "MEMO-P01-625" for h in cyber["items"])


# ------------------------------------------------------ revision tracking

def test_b9_rev_c_vs_d_of_risk_analysis(store):
    """Ghost revisions: neither C nor D exists as a file; the delta lives in
    rev E's history rows, each ref carrying a verified has_file flag."""
    r = store.revision_history("RSK-P01-010")
    assert r["resolution"]["state"] == "all_obsolete"
    assert {"B", "C", "D"} <= set(r["revisions_only_in_history"])
    d = next(h for h in r["history_rows"] if h["rev"] == "D")
    refs = {x["id"]: x["has_file"] for x in d["refs"]}
    assert refs.get("ECR-570") is False and refs.get("RSK-P01-012") is True


def test_b10_all_ecrs_and_status(store):
    """Status lives only in filenames; ECR->affected-document links come from
    the reference graph. (Known limitation, stated: the catalog has no reliable
    date field — docx metadata is placeholder junk; dates exist only inside
    signoff tables, so 'filed in the last year' resolves via content reads.)"""
    r = store.list(doc_type="ECR", include_all=True)
    assert [(i["doc_id"], i["status"], i["signed"]) for i in r["items"]] == [
        ("ECR-577", "not_marked_obsolete", True),
        ("ECR-587", "not_marked_obsolete", True),
        ("ECR-593", "not_marked_obsolete", True)]
    linked = {e["from_doc"] for e in store.trace("ECR-593")["incoming"]}
    assert "BOM-055" in linked                      # ECR -> affected document


# ---------------------------------------------------- cross-document

def test_b11_leakage_risk_to_verification_chain(store):
    """Every hop of the chain is verifiable and the broken link is surfaced."""
    citing = {e["from_doc"] for e in store.trace("RSK_R230")["incoming"]}
    assert {"RSK-P01-013", "VVAM-P01-004"} <= citing
    t28 = store.trace("3P-P01-28")
    assert t28["target"]["kind"] == "referenced_but_missing" and len(t28["incoming"]) >= 3
    assert not store.rollups["3P-P01-33"]["resolution"]["state"] == "all_obsolete"


def test_b12_map_third_party_reports(store):
    """'All third-party test reports': 2 files exist, 14 more are referenced
    but absent — the map must be built on that census, not top-k retrieval."""
    c = store.trace("3P-*")
    assert (c["distinct_referenced"], c["with_file"], c["dangling"]) == (16, 2, 14)
    on_disk = {i["id"] for i in c["ids"] if i["has_file"]}
    assert on_disk == {"3P-P01-32", "3P-P01-33"}


# ------------------------------------------------------- enumeration

def test_b13_how_many_ecrs(store):
    """Both readings, both exact: 3 files on disk; 138 referenced IDs."""
    assert store.list(doc_type="ECR")["counts"]["physical_files"] == 3
    c = store.trace("ECR-*")
    assert (c["distinct_referenced"], c["with_file"], c["dangling"]) == (138, 3, 135)


def test_b14_completed_vs_planned(store):
    """'Completed vs planned' decomposes into catalog facts: the V&V plan's
    cited protocol set (with missing files), and the VVPR population's
    non-empty/report-bearing subsets."""
    plan = store.trace("PLN-P01-065", direction="out")
    protocols = [e for e in plan["outgoing"] if e["to_id"].startswith(("VVPR", "3P"))]
    dangling = [e for e in protocols if isinstance(e["status"], str)
                and "DANGLING" in e["status"]]
    assert len(protocols) >= 40          # planned universe is large...
    assert len(dangling) >= 10           # ...and provably incomplete on disk
    counts = store.list(doc_type="VVPR")["counts"]
    assert counts["non_empty_revisions"] == 74 and counts["physical_files"] == 93
    reports = store.search("Report Section", mode="exact", doc_type="VVPR")
    assert reports["total"] >= 50        # completion evidence exists at scale
