from __future__ import annotations

import sqlite3

from entity_graph import build_entity_graph, write_entity_graph
from incremental_graph import ingest_paper


def _base_papers() -> list[dict]:
    return [
        {
            "paper_id": "p:1",
            "title": "数字治理基础",
            "abstract": "研究数字治理的制度基础。",
            "year": 2021,
            "venue": "治理研究",
            "keywords": ["数字治理"],
            "raw": {"authors": [{"name": "甲", "code": "a1", "institution": "治理大学", "institution_code": "u1"}]},
        },
        {
            "paper_id": "p:2",
            "title": "平台治理机制",
            "abstract": "研究平台治理机制。",
            "year": 2022,
            "venue": "治理研究",
            "raw": {"authors": [{"name": "甲", "code": "a1", "institution": "治理大学", "institution_code": "u1"}]},
        },
    ]


def _new_paper() -> dict:
    return {
        "paper_id": "p:3",
        "title": "数字治理协同演化",
        "abstract": "研究发现数字治理协同能够提升公共服务能力。",
        "year": 2024,
        "venue": "治理研究",
        "keywords": ["数字治理"],
        "references": ["p:1"],
        "raw": {"authors": [{"name": "甲", "code": "a1", "institution": "治理大学", "institution_code": "u1"}]},
    }


def test_incremental_ingest_dry_run_apply_and_duplicate(tmp_path):
    nodes, edges = build_entity_graph(_base_papers())
    summary = write_entity_graph(tmp_path, nodes, edges)
    db_path = tmp_path / "graph.db"

    dry_run = ingest_paper(db_path, _new_paper())
    assert dry_run["status"] == "ready"
    assert dry_run["applied"] is False
    assert dry_run["delta"]["references_resolved"] == 1
    assert dry_run["delta"]["affiliations_merged"] == 1

    with sqlite3.connect(db_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM nodes").fetchone()[0] == summary["nodes"]

    applied = ingest_paper(db_path, _new_paper(), apply=True)
    assert applied["status"] == "applied"
    assert applied["foreign_key_violations"] == 0
    assert applied["counts"]["nodes_after"] - applied["counts"]["nodes_before"] == applied["delta"]["nodes_inserted"]
    assert applied["counts"]["edges_after"] - applied["counts"]["edges_before"] == applied["delta"]["edges_inserted"]

    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        citation = connection.execute(
            "SELECT target_id FROM edges WHERE source_id='p:3' AND relation_type='CITES'"
        ).fetchone()
        assert citation["target_id"] == "p:1"
        affiliation = connection.execute(
            "SELECT properties_json FROM edges WHERE relation_type='AFFILIATED_WITH'"
        ).fetchone()
        assert '"evidence_count":3' in affiliation["properties_json"]
        assert connection.execute(
            "SELECT COUNT(*) FROM incremental_ingest_runs WHERE paper_id='p:3'"
        ).fetchone()[0] == 1
        if summary["query_optimization"]["paper_fts_enabled"]:
            assert connection.execute(
                "SELECT COUNT(*) FROM paper_fts WHERE node_id='p:3'"
            ).fetchone()[0] == 1
    finally:
        connection.close()

    duplicate = ingest_paper(db_path, _new_paper(), apply=True)
    assert duplicate["status"] == "duplicate"
    assert duplicate["applied"] is False
