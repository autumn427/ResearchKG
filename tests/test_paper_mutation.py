from __future__ import annotations

import csv
import json
import sqlite3

import pytest

from entity_graph import build_entity_graph, write_entity_graph
from neo4j_delta import verify_neo4j_delta
from paper_mutation import delete_paper, paper_history, update_paper


def _base_papers() -> list[dict]:
    return [
        {
            "paper_id": "p:1",
            "title": "Base Paper One",
            "abstract": "Original abstract for paper one.",
            "year": 2021,
            "venue": "Shared Journal",
            "keywords": ["Unique Old Topic"],
            "raw": {
                "authors": [
                    {
                        "name": "Shared Author",
                        "code": "a1",
                        "institution": "Shared University",
                        "institution_code": "u1",
                    }
                ]
            },
        },
        {
            "paper_id": "p:2",
            "title": "Base Paper Two",
            "abstract": "Paper two cites paper one.",
            "year": 2022,
            "venue": "Shared Journal",
            "keywords": ["Other Topic"],
            "references": ["p:1"],
            "raw": {
                "authors": [
                    {
                        "name": "Shared Author",
                        "code": "a1",
                        "institution": "Shared University",
                        "institution_code": "u1",
                    }
                ]
            },
        },
    ]


def _replacement() -> dict:
    return {
        "paper_id": "p:1",
        "title": "Updated Paper One",
        "abstract": "Replacement abstract with revised findings.",
        "year": 2025,
        "venue": "New Journal",
        "keywords": ["New Topic"],
        "references": ["p:2"],
        "raw": {
            "authors": [
                {
                    "name": "New Author",
                    "code": "a2",
                    "institution": "New University",
                    "institution_code": "u2",
                }
            ]
        },
    }


def _database(tmp_path):
    nodes, edges = build_entity_graph(_base_papers())
    write_entity_graph(tmp_path / "graph", nodes, edges)
    return tmp_path / "graph" / "graph.db"


def test_update_replaces_outgoing_state_preserves_shared_entities_and_history(tmp_path):
    db_path = _database(tmp_path)
    connection = sqlite3.connect(db_path)
    connection.execute(
        """
        CREATE TABLE paper_embeddings (
          node_id TEXT PRIMARY KEY, model_name TEXT, model_revision TEXT,
          content_sha256 TEXT, dimensions INTEGER, vector_dtype TEXT,
          vector_blob BLOB, updated_at TEXT
        )
        """
    )
    connection.execute(
        "INSERT INTO paper_embeddings VALUES ('p:1','test','v1','old',2,'float16',X'0000','now')"
    )
    connection.commit()
    before_title = connection.execute("SELECT title FROM nodes WHERE node_id='p:1'").fetchone()[0]
    connection.close()

    dry_run = update_paper(db_path, _replacement())
    assert dry_run["status"] == "ready"
    assert dry_run["applied"] is False
    assert dry_run["delta"]["incoming_edges_preserved"] == 1
    connection = sqlite3.connect(db_path)
    assert connection.execute("SELECT title FROM nodes WHERE node_id='p:1'").fetchone()[0] == before_title
    connection.close()

    report = update_paper(db_path, _replacement(), apply=True)
    assert report["status"] == "applied"
    assert report["version_number"] == 1
    assert report["foreign_key_violations"] == 0

    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        paper = connection.execute("SELECT * FROM nodes WHERE node_id='p:1'").fetchone()
        assert paper["title"] == "Updated Paper One"
        assert json.loads(paper["properties_json"])["lifecycle_status"] == "active"
        assert connection.execute(
            "SELECT COUNT(*) FROM edges WHERE source_id='p:2' AND target_id='p:1' AND relation_type='CITES'"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT COUNT(*) FROM edges WHERE source_id='p:1' AND target_id='p:2' AND relation_type='CITES'"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT COUNT(*) FROM nodes WHERE label='Unique Old Topic'"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM nodes WHERE label IN ('Shared Author','Shared University','Shared Journal')"
        ).fetchone()[0] == 3
        affiliation = connection.execute(
            """
            SELECT edge.properties_json
            FROM edges AS edge
            JOIN nodes AS author ON author.node_id=edge.source_id
            JOIN nodes AS institution ON institution.node_id=edge.target_id
            WHERE edge.relation_type='AFFILIATED_WITH'
              AND author.label='Shared Author' AND institution.label='Shared University'
            """
        ).fetchone()
        assert json.loads(affiliation["properties_json"])["source_paper_ids"] == ["p:2"]
        assert connection.execute(
            "SELECT COUNT(*) FROM paper_fts WHERE node_id='p:1' AND title='Updated Paper One'"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT COUNT(*) FROM paper_embeddings WHERE node_id='p:1'"
        ).fetchone()[0] == 0
    finally:
        connection.close()

    history = paper_history(db_path, "p:1", include_snapshots=True)
    assert history["count"] == 1
    assert history["versions"][0]["operation"] == "update"
    assert history["versions"][0]["before_snapshot"]["paper"]["title"] == "Base Paper One"


def test_soft_delete_requires_confirmation_and_preserves_incoming_citation(tmp_path):
    db_path = _database(tmp_path)
    dry_run = delete_paper(db_path, "p:1")
    assert dry_run["status"] == "ready"
    assert dry_run["delta"]["incoming_edges_preserved"] == 1
    with pytest.raises(ValueError, match="confirm-paper-id"):
        delete_paper(db_path, "p:1", apply=True, confirmation="wrong-id")

    report = delete_paper(db_path, "p:1", apply=True, confirmation="p:1")
    assert report["status"] == "applied"
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        paper = connection.execute("SELECT * FROM nodes WHERE node_id='p:1'").fetchone()
        assert json.loads(paper["properties_json"])["lifecycle_status"] == "deleted"
        assert connection.execute("SELECT COUNT(*) FROM edges WHERE source_id='p:1'").fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM edges WHERE source_id='p:2' AND target_id='p:1' AND relation_type='CITES'"
        ).fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM paper_fts WHERE node_id='p:1'").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM nodes WHERE label='Unique Old Topic'").fetchone()[0] == 0
    finally:
        connection.close()
    assert paper_history(db_path, "p:1")["versions"][0]["operation"] == "delete"
    assert delete_paper(db_path, "p:1", apply=True, confirmation="p:1")["status"] == "already_deleted"


def test_update_writes_verified_neo4j_mutation_package(tmp_path):
    db_path = _database(tmp_path)
    delta_root = tmp_path / "mutation-delta"
    report = update_paper(
        db_path,
        _replacement(),
        apply=True,
        neo4j_delta_root=delta_root,
    )
    manifest = json.loads((delta_root / "manifest.json").read_text(encoding="utf-8"))
    apply_cypher = (delta_root / "apply.cypher").read_text(encoding="utf-8")
    assert report["neo4j_delta"]["operation"] == "update"
    assert manifest["schema_version"] == "researchkg.neo4j_mutation_delta.v1"
    assert manifest["delete_edges"] > 0
    assert manifest["delete_nodes"] > 0
    with (delta_root / "delete_edges.csv").open(encoding="utf-8", newline="") as handle:
        delete_ids = {row["edge_id"] for row in csv.DictReader(handle)}
    upsert_ids = set()
    for item in manifest["files"]:
        if item["kind"] != "edges":
            continue
        with (delta_root / item["path"]).open(encoding="utf-8", newline="") as handle:
            upsert_ids.update(row["edge_id"] for row in csv.DictReader(handle))
    assert manifest["edges_expected_absent"] == len(delete_ids - upsert_ids)
    assert verify_neo4j_delta(delta_root)["valid"] is True
    assert apply_cypher.index("DELETE relationship") < apply_cypher.index("MERGE (n:Entity:Paper")
    assert "WHERE NOT (node)--()" in apply_cypher


def test_mutation_delta_failure_rolls_back_sqlite(tmp_path):
    db_path = _database(tmp_path)
    delta_root = tmp_path / "already-exists"
    delta_root.mkdir()
    connection = sqlite3.connect(db_path)
    before = connection.execute("SELECT title FROM nodes WHERE node_id='p:1'").fetchone()[0]
    connection.close()

    with pytest.raises(FileExistsError):
        update_paper(db_path, _replacement(), apply=True, neo4j_delta_root=delta_root)

    connection = sqlite3.connect(db_path)
    after = connection.execute("SELECT title FROM nodes WHERE node_id='p:1'").fetchone()[0]
    audit_table = connection.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='paper_mutation_runs'"
    ).fetchone()[0]
    connection.close()
    assert after == before
    assert audit_table == 0
