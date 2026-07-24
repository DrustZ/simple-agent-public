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

def test_r2_risk_survey_exact_set(store):
    """Survey = catalog set (incl. title-only matches like the Risk Mgmt Plan),
    with all-obsolete lineages disclosed, empties excluded. EXACT set equality —
    a subset check would hide false positives."""
    r = store.list(title_query="risk")
    ids = {i["doc_id"] for i in r["items"]}
    assert ids == {"RSK-P01-013", "RSK-P01-016", "RSK-P01-017", "RSK-P01-020",
                   "PLN-P01-063"}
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
    d_refs = {x["id"]: x["has_file"] for x in d["refs"]}
    assert d_refs.get("ECR-570") is False        # cited but absent — flagged
    assert d_refs.get("RSK-P01-012") is True     # cited and on disk
    c = next(h for h in r["history_rows"] if h["rev"] == "C")
    assert any(x["id"] == "ECR-444" for x in c["refs"])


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
    assert t["target"]["kind"] == "referenced_but_missing"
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
        "list_documents", "search_corpus", "search_multi", "read_passages",
        "resolve_document", "get_revision_history", "trace_references"}


# --------------------------------------- regressions from adversarial review

def test_exact_search_escapes_like_wildcards(store):
    """'X_ray' must NOT match 'X-ray': LIKE metacharacters are escaped, so only
    true literal occurrences (e.g. the X_RAY_ON log token) count."""
    r = store.search("X_ray", mode="exact")
    assert 0 < r["total"] <= 5, r["total"]


def test_empty_query_rejected(store):
    assert "error" in store.search("   ")


def test_typo_refs_normalized_in_graph(store):
    """DHF-008 cites 'MEMO-MX1-665' (typo) — after TYPO_MAP normalization the
    edge must resolve, and known typos must vanish from the dangling report."""
    inc = store.trace("MEMO-P01-665")["incoming"]
    assert any(e["from_doc"] == "DHF-008" for e in inc)
    dang = set(store.trace("DHF-008", direction="out")["outgoing_dangling"])
    assert "DHF-P01-008" not in dang and "MEMO-MX1-665" not in dang


def test_duplicate_not_indexed(store):
    """The text-identical VVPR-SWV-027@B.1 copy stays in the catalog but must
    not be indexed (double hits / double mention counts)."""
    n = store.db.execute("SELECT count(*) FROM chunk_store WHERE dir=?",
                         ("VVPR-SWV-027@B.1",)).fetchone()[0]
    assert n == 0
    n = store.db.execute("SELECT count(*) FROM refs WHERE from_dir=?",
                         ("VVPR-SWV-027@B.1",)).fetchone()[0]
    assert n == 0


def test_overlapping_concatenated_ids():
    """The URRA concatenates IDs without separators: both must extract; spaced
    variants canonicalize at extraction time."""
    from agent.corpus.refs import extract_ids
    ids = {rid for rid, _ in extract_ids("RSK_R230PRD20.9 and RSK R231, PRD 1.9")}
    assert {"RSK_R230", "PRD20.9", "RSK_R231", "PRD1.9"} <= ids


def test_revision_history_ignores_form_template_lineage(store):
    """ECR-577 (rev A on disk) embeds the QSF form template's own A..H revision
    table — those letters are the FORM's history, not the document's."""
    r = store.revision_history("ECR-577")
    assert r["revisions_only_in_history"] == []


def test_table_pagination_reaches_exhaustive(store):
    out = store.read("ECR-577", locator="t:1")
    hops = 0
    while out.get("next_cursor") and hops < 500:
        out = store.read("ECR-577", locator="t:1", cursor=out["next_cursor"])
        hops += 1
    assert out["is_exhaustive"] is True


def test_read_nonexistent_locators_error(store):
    assert "error" in store.read("ECR-577", locator="t:99")
    assert "error" in store.read("ECR-577", locator="s:Totally Fabricated Heading")


def test_malformed_args_return_structured_errors():
    """LLM-generated garbage cursors/locators must come back as structured
    errors through the tool boundary, never abort the agent run."""
    import json
    from agent.tools import list_documents, read_passages
    assert "error" in json.loads(list_documents.invoke({"cursor": "zzz"}))
    assert "error" in json.loads(read_passages.invoke(
        {"doc_id": "ECR-577", "locator": "t:one"}))


def test_resolve_case_insensitive(store):
    assert store.resolve("ecr-577")["found"] is True
    assert store.resolve("rsk-p01-010")["found"] is True


def test_read_explicit_obsolete_rev_warns(store):
    r = store.read("PLN-P01-065", rev="A")
    assert any("obsolete" in w.lower() for w in r["warnings"])


def test_list_pagination_roundtrip(store):
    got, cur = [], None
    while True:
        page = store.list(doc_type="VVPR", include_all=True, limit=40, cursor=cur)
        got += page["items"]
        if not page["next_cursor"]:
            assert page["is_exhaustive"] is True
            break
        cur = page["next_cursor"]
    assert len(got) == 93


def test_spaced_requirement_id_repaired(store):
    r = store.trace("RSK R230")
    assert r["id"] == "RSK_R230"
    assert r["incoming"]


def test_referenced_id_census(store):
    """'How many ECRs' second reading: distinct ECR numbers referenced in
    bodies, split into with-file vs dangling — must be a one-call answer."""
    r = store.trace("ECR-*")
    assert r["kind"] == "referenced_id_census"
    assert r["with_file"] == 3
    assert r["distinct_referenced"] > 100
    assert r["distinct_referenced"] == r["with_file"] + r["dangling"]
    ids = {i["id"] for i in r["ids"]}
    assert {"ECR-577", "ECR-587", "ECR-593"} <= ids


# ----------------------------------- regressions from the production audit

def test_vmerge_effective_text_materialized(store):
    """vMerge continuation rows must inherit the restart cell's text ('eff') so
    result rows keep their Requirement-ID link."""
    n = store.db.execute(
        "SELECT count(*) FROM rows WHERE cells LIKE '%\"eff\"%'").fetchone()[0]
    assert n > 500, f"only {n} rows carry inherited effective text"


def test_spaced_requirement_ids_ingested(store):
    """DR-P01-005 writes 'RSK R###' with a space — those edges must be in the
    graph at ingest, not repaired at query time."""
    n = store.db.execute(
        "SELECT count(*) FROM refs WHERE from_doc='DR-P01-005' AND "
        "to_id LIKE 'RSK_R%'").fetchone()[0]
    assert n >= 10, f"DR-P01-005 risk-ID edges missing: {n}"


def test_edge_provenance_samples(store):
    """Every hop must be able to answer 'which row established this edge'."""
    inc = store.trace("RSK_R230")["incoming"]
    assert inc and any(e["evidence"] and "loc" in e["evidence"] for e in inc)
    out = store.trace("DHF-008", direction="out")["outgoing"]
    assert any(e.get("evidence") for e in out)


def test_incoming_trace_edges_emit_resolvable_lineage_citations(store):
    incoming = store.trace("3P-P01-33")["incoming"]
    anchored = [
        edge["evidence"]["citation"]
        for edge in incoming
        if edge.get("evidence") and edge["evidence"].get("citation")
    ]
    assert anchored
    assert any(
        citation["doc_id"] == "DHF-008"
        and citation["rev"] == "D"
        and citation["locator"] == "t:2:r:144"
        for citation in anchored
    )
    assert all(store.resolve_citation(citation)["valid"] for citation in anchored)


def test_unanchored_trace_samples_do_not_manufacture_citations(store):
    outgoing = store.trace("3P-P01-33")["outgoing"]
    unanchored = [
        edge["evidence"]
        for edge in outgoing
        if edge.get("evidence") and edge["evidence"].get("loc") == "s:"
    ]
    assert unanchored
    assert all("citation" not in evidence for evidence in unanchored)


def test_outgoing_trace_edges_emit_only_resolvable_lineage_citations(store):
    outgoing = store.trace("ECR-593")["outgoing"]
    anchored = [
        edge["evidence"]["citation"]
        for edge in outgoing
        if edge.get("evidence") and edge["evidence"].get("citation")
    ]
    assert anchored
    assert any(
        citation["doc_id"] == "ECR-593"
        and citation["rev"] == "A"
        and citation["locator"].startswith("t:")
        for citation in anchored
    )
    assert all(store.resolve_citation(citation)["valid"] for citation in anchored)


def test_trace_three_state_targets(store):
    """A fabricated ID must be 'unseen', never a fake dangling reference."""
    assert store.trace("TOTALLYFAKE-999")["target"]["kind"] == "unseen"
    assert store.trace("3P-P01-28")["target"]["kind"] == "referenced_but_missing"
    assert store.trace("ECR-577")["target"]["kind"] == "file_present"


def test_resolve_citation_recomputes_from_source(store):
    """The validator re-reads the source and recomputes the hash: fabricated
    spans and tampered hashes must fail even against a real document."""
    hit = store.search("dielectric and leakage")["items"][0]
    c = dict(hit["citation"])
    assert store.resolve_citation(c)["valid"] is True
    tampered = dict(c, evidence_span="This text was never in the document x" * 3)
    assert store.resolve_citation(tampered)["valid"] is False
    badhash = dict(c, content_hash="sha1:000000000000")
    assert store.resolve_citation(badhash)["valid"] is False
    negative = dict(c, locator="b:-3")
    assert store.resolve_citation(negative)["valid"] is False


def test_search_citations_read_back(store):
    """Search-emitted locators must round-trip through read_passages — the
    s:heading#N chunk-index scheme must be resolvable, not reinterpreted."""
    for q in ("dielectric and leakage", "radiated emissions"):
        for h in store.search(q)["items"][:3]:
            got = store.read(h["doc_id"], rev=h["rev"],
                             locator=h["citation"]["locator"]
                             if not h["citation"]["locator"].startswith("t:")
                             else h["citation"]["locator"].rsplit(":r:", 1)[0])
            assert got.get("items"), (h["doc_id"], h["citation"]["locator"])


def test_concurrent_reads_thread_safe(store):
    """32-thread stress on shared store: no InterfaceError/TypeError storms."""
    import threading
    errs = []

    def work():
        try:
            for _ in range(15):
                store.list(doc_type="VVPR")
                store.search("leakage")
                store.trace("RSK_R230")
        except Exception as e:  # noqa: BLE001 — the assertion IS the catch-all
            errs.append(repr(e))

    threads = [threading.Thread(target=work) for _ in range(16)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errs == [], errs[:5]


def test_status_counts_disclose_scope(store):
    """counts describe the full scope; the filtered view has its own total."""
    r = store.list(doc_type="PLN", status="obsolete")
    assert r["counts"]["physical_files"] == 21          # full scope
    assert r["filtered_total"] == len(r["items"]) < 21  # filtered view
    assert "FULL matched scope" in r["counts_scope"]


def test_read_budget_survives_giant_blocks(store):
    """A single huge markdown block must not bust the read budget."""
    out = store.read("VVAM-P01-004", cursor="b:0")
    assert out["items"]
    assert all(len(i["text"]) <= 6000 for i in out["items"])


def test_obsolete_filtering_disclosed_not_silent(store):
    """Hits hidden by the default obsolete filter must be disclosed — 'filtered
    out' must never read as 'does not exist'."""
    r = store.search("21 CFR 820.30", mode="exact")
    assert r["total"] == 0
    assert r.get("obsolete_hits_hidden", 0) >= 1
    assert "include_obsolete" in r["note"]


def test_header_metadata_extracted(stats):
    """Page headers carry effective dates + revision letters; conflicts with
    the filename revision are surfaced, not ignored."""
    assert stats["header_effective_dates"] > 50
    assert isinstance(stats["header_rev_conflicts"], list)
