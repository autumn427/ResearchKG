from __future__ import annotations

import sqlite3

from claim_graph import claim_graph_status, materialize_claim_graph
from claim_relations import extract_claims_to_database, score_claim_relations
from entity_graph import build_entity_graph, write_entity_graph


class EntailmentScorer:
    model_name = "fake/claim-graph-entailment"
    model_revision = "test"

    def score_pairs(self, pairs):
        return [
            {"entailment": 0.96, "neutral": 0.03, "contradiction": 0.01}
            for _ in pairs
        ]


class UncertainRelatedScorer:
    model_name = "fake/claim-graph-related"
    model_revision = "test"

    def score_pairs(self, pairs):
        return [
            {"entailment": 0.20, "neutral": 0.60, "contradiction": 0.20}
            for _ in pairs
        ]


def _papers() -> list[dict]:
    return [
        {
            "paper_id": "paper:one",
            "title": "数字化与企业创新",
            "year": 2020,
            "abstract": "研究表明，数字化显著促进企业创新。",
            "venue": "测试期刊一",
            "raw": {"authors": [{"name": "作者甲", "code": "a"}]},
        },
        {
            "paper_id": "paper:two",
            "title": "数字技术驱动创新",
            "year": 2021,
            "abstract": "结果显示，数字化能够促进企业创新。",
            "venue": "测试期刊二",
            "raw": {"authors": [{"name": "作者乙", "code": "b"}]},
        },
    ]


def test_claims_are_persisted_as_first_class_graph_nodes(tmp_path) -> None:
    nodes, edges = build_entity_graph(_papers())
    write_entity_graph(tmp_path, nodes, edges)
    db_path = tmp_path / "graph.db"
    extract_claims_to_database(db_path)
    score_claim_relations(
        db_path,
        scorer=EntailmentScorer(),
        paper_ids=["paper:one"],
        paper_limit=1,
        candidate_limit=5,
        pair_limit=1,
        include_text=True,
        candidate_min_overlap=0.0,
    )

    preview = materialize_claim_graph(db_path)
    assert preview["applied"] is False
    assert preview["claim_nodes"] == 2
    assert preview["assertion_edges"] == 2
    assert preview["claim_relation_edges"] == 1

    applied = materialize_claim_graph(db_path, apply=True)
    assert applied["claim_nodes_upserted"] == 2
    assert applied["relation_edges_upserted"] == 1

    connection = sqlite3.connect(db_path)
    try:
        assert connection.execute(
            "SELECT COUNT(*) FROM nodes WHERE node_type='claim'"
        ).fetchone()[0] == 2
        assert connection.execute(
            "SELECT COUNT(*) FROM edges WHERE relation_type='ASSERTS'"
        ).fetchone()[0] == 2
        assert connection.execute(
            "SELECT COUNT(*) FROM edges WHERE relation_type='CLAIM_AGREES_WITH'"
        ).fetchone()[0] == 1
        evidence = connection.execute(
            "SELECT evidence_json FROM edges WHERE relation_type='ASSERTS' LIMIT 1"
        ).fetchone()[0]
        assert "evidence_text" in evidence
    finally:
        connection.close()

    rerun = materialize_claim_graph(db_path, apply=True)
    assert rerun["stale_edges_deleted"] == 0
    status = claim_graph_status(db_path)
    assert status["available"] is True
    assert status["claim_nodes"] == 2
    assert status["relation_types"]["ASSERTS"] == 2


def test_structurally_related_claims_keep_direction_unresolved(tmp_path) -> None:
    nodes, edges = build_entity_graph(_papers())
    write_entity_graph(tmp_path, nodes, edges)
    db_path = tmp_path / "graph.db"
    extract_claims_to_database(db_path)
    report = score_claim_relations(
        db_path,
        scorer=UncertainRelatedScorer(),
        paper_ids=["paper:one"],
        paper_limit=1,
        candidate_limit=5,
        pair_limit=1,
        include_text=True,
        candidate_min_overlap=0.0,
    )
    assert report["incomparable_claim_pairs"] == 1

    applied = materialize_claim_graph(db_path, apply=True)
    assert applied["relation_types"] == {"CLAIM_RELATED_TO": 1}
    connection = sqlite3.connect(db_path)
    try:
        row = connection.execute(
            "SELECT evidence_json,properties_json FROM edges WHERE relation_type='CLAIM_RELATED_TO'"
        ).fetchone()
        assert row is not None
        assert '"related_but_direction_unresolved"' in row[0]
        assert '"direction_resolved": false' in row[1]
    finally:
        connection.close()
