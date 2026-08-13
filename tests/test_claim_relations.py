from __future__ import annotations

import sqlite3

import pytest

from claim_relations import (
    FORMULA_VERSION,
    _hash_model_artifact,
    extract_claim_mentions,
    extract_claims_to_database,
    get_argument_graph,
    get_claim_assessment,
    relation_label,
    score_claim_relations,
    signed_nli_score,
)
from entity_graph import build_entity_graph, write_entity_graph


class FakeNLIScorer:
    model_name = "fake/chinese-nli"
    model_revision = "test-revision"

    def score_pairs(self, pairs):
        results = []
        for premise, hypothesis in pairs:
            if ("促进" in premise and "抑制" in hypothesis) or ("抑制" in premise and "促进" in hypothesis):
                results.append({"entailment": 0.02, "neutral": 0.03, "contradiction": 0.95})
            elif "数字化" in premise and "数字化" in hypothesis:
                results.append({"entailment": 0.92, "neutral": 0.06, "contradiction": 0.02})
            else:
                results.append({"entailment": 0.05, "neutral": 0.90, "contradiction": 0.05})
        return results


class AlwaysEntailScorer:
    model_name = "fake/always-entail"
    model_revision = "test-revision"

    def score_pairs(self, pairs):
        return [{"entailment": 0.98, "neutral": 0.01, "contradiction": 0.01} for _ in pairs]


class AlwaysContradictScorer:
    model_name = "fake/always-contradict"
    model_revision = "test-revision"

    def score_pairs(self, pairs):
        return [{"entailment": 0.01, "neutral": 0.01, "contradiction": 0.98} for _ in pairs]


class StrongNeutralScorer:
    model_name = "fake/strong-neutral"
    model_revision = "test-revision"

    def score_pairs(self, pairs):
        return [{"entailment": 0.50, "neutral": 0.10, "contradiction": 0.40} for _ in pairs]


def _papers():
    shared_author = {
        "name": "Alice",
        "code": "alice",
        "institution": "Evidence University",
        "institution_code": "evidence-u",
    }
    return [
        {
            "paper_id": "paper:one",
            "title": "企业数字化促进创新",
            "year": 2020,
            "abstract": "研究表明，2010—2015年数字化显著促进企业创新。",
            "venue": "Evidence Journal",
            "source": "fixture",
            "source_url": "https://example.test/one",
            "reference_number": "ONE",
            "keywords": ["数字化", "创新"],
            "raw": {"authors": [shared_author]},
        },
        {
            "paper_id": "paper:two",
            "title": "数字技术驱动企业创新",
            "year": 2021,
            "abstract": "结果显示，2010年至2015年数字化能够促进企业创新。",
            "venue": "Evidence Journal",
            "source": "fixture",
            "source_url": "https://example.test/two",
            "reference_number": "TWO",
            "keywords": ["数字化", "创新"],
            "raw": {"authors": [shared_author]},
        },
    ]


def test_extract_claim_mentions_preserves_evidence_and_claim_time():
    abstract = "本文采用面板模型。研究表明，2010—2015年数字化促进企业创新。结果显示，2020年作用更强。"
    claims = extract_claim_mentions(abstract, max_claims=3)

    assert len(claims) == 2
    assert claims[0].claim_text == claims[0].evidence_text
    assert abstract[claims[0].evidence_start : claims[0].evidence_end].strip() == claims[0].evidence_text
    assert (claims[0].temporal_start, claims[0].temporal_end) == (2010, 2015)
    assert (claims[1].temporal_start, claims[1].temporal_end) == (2020, 2020)
    assert extract_claim_mentions("") == []
    assert extract_claim_mentions("此外，经过一系列稳健性测试后发现研究结论仍然保持不变。") == []
    assert extract_claim_mentions("在此基础上，本文提出了建议。") == []
    assert extract_claim_mentions("最后，本文提出了相应的政策建议。") == []
    assert extract_claim_mentions("研究结论可为相关政策制定提供参考。") == []
    substantive = extract_claim_mentions("本文提出数字基础设施投资能够促进企业创新。")
    assert [claim.claim_text for claim in substantive] == ["本文提出数字基础设施投资能够促进企业创新。"]


def test_bidirectional_signed_formula_is_symmetric_and_bounded():
    forward = {"entailment": 0.81, "neutral": 0.15, "contradiction": 0.04}
    reverse = {"entailment": 0.49, "neutral": 0.42, "contradiction": 0.09}
    score = signed_nli_score(forward, reverse)
    swapped = signed_nli_score(reverse, forward)

    assert score == swapped
    assert score["entailment_symmetric"] == pytest.approx(0.63)
    assert score["contradiction_symmetric"] == pytest.approx(0.06)
    assert score["raw_signed_score"] == pytest.approx(0.57)
    assert -1 <= score["raw_signed_score"] <= 1
    assert relation_label(0.7) == "高度一致"
    assert relation_label(-0.7) == "高度矛盾"
    assert relation_label(None, comparable=False) == "不可比较"
    contradiction = signed_nli_score(
        {"entailment": 0.01, "neutral": 0.04, "contradiction": 0.95},
        {"entailment": 0.02, "neutral": 0.03, "contradiction": 0.95},
    )
    assert contradiction["raw_signed_score"] < -0.9


def test_extract_score_store_and_read_claim_assessment(tmp_path):
    nodes, edges = build_entity_graph(_papers())
    write_entity_graph(tmp_path, nodes, edges)
    db = tmp_path / "graph.db"

    extraction = extract_claims_to_database(db)
    assert extraction["papers_seen"] == 2
    assert extraction["with_claims"] == 2
    assert extraction["claims"] == 2

    scoring = score_claim_relations(
        db,
        scorer=FakeNLIScorer(),
        paper_ids=["paper:one"],
        paper_limit=1,
        candidate_limit=5,
        pair_limit=1,
        include_text=False,
        candidate_min_overlap=0.0,
    )
    assert scoring["paper_pairs_scored"] == 1
    assert scoring["claim_pairs_scored"] == 1
    assert scoring["formula_version"] == FORMULA_VERSION

    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    try:
        assessment = get_claim_assessment(connection, "paper:one")
        relation = assessment["relations"][0]
        assert assessment["status"] == "scored"
        assert assessment["quality"]["quality_score"] > 0.4
        assert assessment["quality"]["method_version"] == "evidence_quality_proxy_v2"
        assert "不代表论文结论为真" in assessment["quality"]["components"]["note"]
        assert relation["signed_score"] > 0.8
        assert relation["relation_label"] == "高度一致"
        assert relation["comparable_pairs"] == 1
        assert relation["calibrated"] is False
        assert 0 < relation["assessment_confidence"] < 1
        assert relation["evidence_pairs"][0]["temporal_status"] == "overlapping_explicit_time"
        assert relation["evidence_pairs"][0]["selected_claim"].startswith("研究表明")
        assert relation["evidence_pairs"][0]["other_claim"].startswith("结果显示")
        argument_graph = get_argument_graph(connection, "paper:one")
        assert any(node["node_type"] == "claim" for node in argument_graph["nodes"])
        assert any(edge["relation_type"] == "ASSERTS" for edge in argument_graph["edges"])
        assert any(edge["relation_type"] == "CLAIM_AGREES_WITH" for edge in argument_graph["edges"])
        run = connection.execute(
            "SELECT claim_snapshot_sha256 FROM claim_relation_runs ORDER BY started_at DESC LIMIT 1"
        ).fetchone()
        assert len(run["claim_snapshot_sha256"]) == 64
    finally:
        connection.close()

    rerun = extract_claims_to_database(db)
    assert rerun["processed"] == 0
    assert rerun["skipped_unchanged"] == 2


def test_non_overlapping_explicit_time_is_incomparable(tmp_path):
    papers = _papers()
    papers[1]["abstract"] = "结果显示，2020年至2022年数字化能够促进企业创新。"
    nodes, edges = build_entity_graph(papers)
    write_entity_graph(tmp_path, nodes, edges)
    db = tmp_path / "graph.db"
    extract_claims_to_database(db)
    score_claim_relations(
        db,
        scorer=FakeNLIScorer(),
        paper_ids=["paper:one"],
        paper_limit=1,
        candidate_limit=5,
        pair_limit=1,
        include_text=False,
    )

    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    try:
        assessment = get_claim_assessment(connection, "paper:one")
        relation = assessment["relations"][0]
        assert relation["signed_score"] is None
        assert relation["relation_label"] == "不可比较"
        assert relation["evidence_pairs"][0]["incomparability_reason"] == "non_overlapping_explicit_time"
    finally:
        connection.close()


def test_low_claim_overlap_blocks_false_nli_entailment(tmp_path):
    papers = _papers()
    papers[0]["abstract"] = "研究表明，苹果种植能够提高农户收入。"
    papers[1]["abstract"] = "结果显示，晴朗天气可以改善居民健康。"
    nodes, edges = build_entity_graph(papers)
    write_entity_graph(tmp_path, nodes, edges)
    db = tmp_path / "graph.db"
    extract_claims_to_database(db)
    score_claim_relations(
        db,
        scorer=AlwaysEntailScorer(),
        paper_ids=["paper:one"],
        paper_limit=1,
        candidate_limit=5,
        pair_limit=1,
        include_text=False,
        candidate_min_overlap=0.0,
        proposition_prefilter=False,
    )

    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    try:
        relation = get_claim_assessment(connection, "paper:one")["relations"][0]
        assert relation["signed_score"] is None
        assert relation["evidence_pairs"][0]["raw_signed_score"] > 0.9
        assert relation["evidence_pairs"][0]["incomparability_reason"] == "insufficient_claim_overlap"
        argument_graph = get_argument_graph(connection, "paper:one")
        assert not any(node["node_id"] == "paper:two" for node in argument_graph["nodes"])
    finally:
        connection.close()


def test_proposition_prefilter_skips_unaligned_pair_before_nli(tmp_path):
    papers = _papers()
    papers[0]["abstract"] = "研究表明，苹果种植能够提高农户收入。"
    papers[1]["abstract"] = "结果显示，晴朗天气可以改善居民健康。"
    nodes, edges = build_entity_graph(papers)
    write_entity_graph(tmp_path, nodes, edges)
    db = tmp_path / "graph.db"
    extract_claims_to_database(db)
    scoring = score_claim_relations(
        db,
        scorer=AlwaysEntailScorer(),
        paper_ids=["paper:one"],
        paper_limit=1,
        candidate_limit=5,
        pair_limit=1,
        include_text=False,
        candidate_min_overlap=0.0,
    )
    assert scoring["candidate_pairs"] == 0
    assert scoring["skipped_proposition_mismatch"] >= 1


def test_duplicate_abstract_guard_quarantines_cross_title_content(tmp_path):
    papers = _papers()
    papers[1]["title"] = "完全不同的公共卫生研究"
    papers[1]["abstract"] = papers[0]["abstract"]
    nodes, edges = build_entity_graph(papers)
    write_entity_graph(tmp_path, nodes, edges)
    db = tmp_path / "graph.db"

    report = extract_claims_to_database(db)
    assert report["content_audit"]["suspicious_duplicate_groups"] == 1
    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    try:
        audit_rows = connection.execute(
            "SELECT duplicate_status FROM paper_content_audit ORDER BY paper_id"
        ).fetchall()
        assert {row["duplicate_status"] for row in audit_rows} == {"suspicious_duplicate"}
        assert connection.execute(
            "SELECT MAX(quality_score) FROM paper_evidence_quality"
        ).fetchone()[0] <= 0.55
    finally:
        connection.close()

    scoring = score_claim_relations(
        db,
        scorer=AlwaysEntailScorer(),
        paper_ids=["paper:one"],
        paper_limit=1,
        candidate_limit=5,
        pair_limit=1,
        include_text=False,
    )
    assert scoring["paper_pairs_scored"] == 0
    assert scoring["skipped_contaminated"] >= 1


def test_positive_nli_requires_aligned_cause_and_target(tmp_path):
    papers = _papers()
    papers[0]["abstract"] = "研究表明，甩挂运输绩效评价促进物流企业开展甩挂运输业务。"
    papers[1]["abstract"] = "结果显示，价值共创促进物流企业动态能力。"
    nodes, edges = build_entity_graph(papers)
    write_entity_graph(tmp_path, nodes, edges)
    db = tmp_path / "graph.db"
    extract_claims_to_database(db)
    score_claim_relations(
        db,
        scorer=AlwaysEntailScorer(),
        paper_ids=["paper:one"],
        paper_limit=1,
        candidate_limit=5,
        pair_limit=1,
        include_text=False,
        min_lexical_overlap=0.0,
        candidate_min_overlap=0.0,
        proposition_prefilter=False,
    )

    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    try:
        evidence = get_claim_assessment(connection, "paper:one")["relations"][0][
            "evidence_pairs"
        ][0]
        assert evidence["raw_signed_score"] > 0.9
        assert evidence["signed_score"] is None
        assert evidence["incomparability_reason"] == "insufficient_proposition_alignment"
    finally:
        connection.close()


def test_effect_words_inside_document_titles_do_not_create_alignment(tmp_path):
    papers = _papers()
    papers[0]["abstract"] = "研究表明，体教融合促进青少年健康发展。"
    papers[1]["abstract"] = (
        "结果显示，《关于深化体教融合促进青少年健康发展的意见》"
        "为竞技体育人才培养提供了契机。"
    )
    nodes, edges = build_entity_graph(papers)
    write_entity_graph(tmp_path, nodes, edges)
    db = tmp_path / "graph.db"
    extract_claims_to_database(db)
    score_claim_relations(
        db,
        scorer=AlwaysEntailScorer(),
        paper_ids=["paper:one"],
        paper_limit=1,
        candidate_limit=5,
        pair_limit=1,
        include_text=False,
        min_lexical_overlap=0.0,
        candidate_min_overlap=0.0,
        proposition_prefilter=False,
    )

    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    try:
        evidence = get_claim_assessment(connection, "paper:one")["relations"][0][
            "evidence_pairs"
        ][0]
        assert evidence["signed_score"] is None
        assert evidence["incomparability_reason"] == "insufficient_proposition_alignment"
    finally:
        connection.close()


def test_claim_index_finds_related_claims_without_metadata_edges(tmp_path):
    papers = _papers()
    papers[0]["title"] = "数字技术与创新研究"
    papers[0]["venue"] = "Journal One"
    papers[0]["raw"] = {"authors": [{"name": "Author One", "code": "author-one"}]}
    papers[1]["title"] = "企业转型效果检验"
    papers[1]["venue"] = "Journal Two"
    papers[1]["raw"] = {"authors": [{"name": "Author Two", "code": "author-two"}]}
    papers[0]["abstract"] = "研究表明，数字化显著促进企业创新。"
    papers[1]["abstract"] = "结果显示，数字化能够促进企业创新。"
    papers[0]["keywords"] = []
    papers[1]["keywords"] = []
    nodes, edges = build_entity_graph(papers)
    write_entity_graph(tmp_path, nodes, edges)
    db = tmp_path / "graph.db"
    connection = sqlite3.connect(db)
    try:
        connection.execute("DELETE FROM edges")
        connection.commit()
    finally:
        connection.close()

    extract_claims_to_database(db)
    scoring = score_claim_relations(
        db,
        scorer=AlwaysEntailScorer(),
        paper_ids=["paper:one"],
        paper_limit=1,
        candidate_limit=3,
        pair_limit=1,
        include_text=False,
        claim_candidate_limit=10,
    )
    assert scoring["paper_pairs_scored"] == 1
    assert scoring["claim_index_pairs_selected"] == 1

    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    try:
        relation = get_claim_assessment(connection, "paper:one")["relations"][0]
        assert any(
            evidence["feature_type"] == "claim_text_index"
            for evidence in relation["candidate_evidence"]
        )
    finally:
        connection.close()


def test_local_model_artifact_hash_is_deterministic_and_content_sensitive(tmp_path):
    model_dir = tmp_path / "model"
    model_dir.mkdir()
    (model_dir / "config.json").write_text('{"model_type":"test"}', encoding="utf-8")
    (model_dir / "weights.bin").write_bytes(b"weights-v1")
    first = _hash_model_artifact(model_dir)
    second = _hash_model_artifact(model_dir)
    assert first == second
    assert first is not None and len(first) == 64
    (model_dir / "weights.bin").write_bytes(b"weights-v2")
    assert _hash_model_artifact(model_dir) != first


def test_negative_nli_requires_explicit_opposing_polarity(tmp_path):
    nodes, edges = build_entity_graph(_papers())
    write_entity_graph(tmp_path, nodes, edges)
    db = tmp_path / "graph.db"
    extract_claims_to_database(db)
    score_claim_relations(
        db,
        scorer=AlwaysContradictScorer(),
        paper_ids=["paper:one"],
        paper_limit=1,
        candidate_limit=5,
        pair_limit=1,
        include_text=False,
    )

    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    try:
        evidence = get_claim_assessment(connection, "paper:one")["relations"][0][
            "evidence_pairs"
        ][0]
        assert evidence["raw_signed_score"] < -0.9
        assert evidence["signed_score"] is None
        assert evidence["incomparability_reason"] == "no_explicit_opposing_polarity"
    finally:
        connection.close()


def test_negative_nli_requires_aligned_cause_and_target(tmp_path):
    papers = _papers()
    papers[0]["abstract"] = "研究表明，亲子依恋对问题性网络使用具有负向预测作用。"
    papers[1]["abstract"] = "结果显示，家庭经济压力对青少年抑郁具有正向预测作用。"
    nodes, edges = build_entity_graph(papers)
    write_entity_graph(tmp_path, nodes, edges)
    db = tmp_path / "graph.db"
    extract_claims_to_database(db)
    score_claim_relations(
        db,
        scorer=AlwaysContradictScorer(),
        paper_ids=["paper:one"],
        paper_limit=1,
        candidate_limit=5,
        pair_limit=1,
        include_text=False,
        min_lexical_overlap=0.0,
        candidate_min_overlap=0.0,
        proposition_prefilter=False,
    )

    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    try:
        evidence = get_claim_assessment(connection, "paper:one")["relations"][0][
            "evidence_pairs"
        ][0]
        assert evidence["raw_signed_score"] < -0.9
        assert evidence["signed_score"] is None
        assert evidence["incomparability_reason"] == "unaligned_opposing_effect"
    finally:
        connection.close()


def test_aligned_opposing_effect_is_retained_as_contradiction(tmp_path):
    papers = _papers()
    papers[0]["abstract"] = "研究表明，数字化显著促进企业创新。"
    papers[1]["abstract"] = "结果显示，数字化显著抑制企业创新。"
    nodes, edges = build_entity_graph(papers)
    write_entity_graph(tmp_path, nodes, edges)
    db = tmp_path / "graph.db"
    extract_claims_to_database(db)
    score_claim_relations(
        db,
        scorer=AlwaysContradictScorer(),
        paper_ids=["paper:one"],
        paper_limit=1,
        candidate_limit=5,
        pair_limit=1,
        include_text=False,
        candidate_min_overlap=0.0,
    )

    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    try:
        evidence = get_claim_assessment(connection, "paper:one")["relations"][0][
            "evidence_pairs"
        ][0]
        assert evidence["signed_score"] < -0.9
        assert evidence["relation_label"] == "高度矛盾"
        assert evidence["incomparability_reason"] == ""
    finally:
        connection.close()


def test_neutral_nli_requires_proposition_alignment(tmp_path):
    papers = _papers()
    papers[0]["abstract"] = "研究表明，荷马是西方文学最有影响力的作者。"
    papers[1]["abstract"] = "结果显示，说谎者悖论是最古老最有影响的悖论。"
    nodes, edges = build_entity_graph(papers)
    write_entity_graph(tmp_path, nodes, edges)
    db = tmp_path / "graph.db"
    extract_claims_to_database(db)
    score_claim_relations(
        db,
        scorer=StrongNeutralScorer(),
        paper_ids=["paper:one"],
        paper_limit=1,
        candidate_limit=5,
        pair_limit=1,
        include_text=False,
        min_lexical_overlap=0.0,
        candidate_min_overlap=0.0,
        proposition_prefilter=False,
    )

    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    try:
        evidence = get_claim_assessment(connection, "paper:one")["relations"][0][
            "evidence_pairs"
        ][0]
        assert -0.20 < evidence["raw_signed_score"] < 0.20
        assert evidence["signed_score"] is None
        assert evidence["incomparability_reason"] == "insufficient_neutral_alignment"
    finally:
        connection.close()
