from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import entity_resolution
from entity_resolution import (
    ensure_entity_resolution_schema,
    entity_resolution_cluster_detail,
    entity_resolution_status,
    generate_entity_resolution_candidates,
    resolve_entities_automatically,
    sync_entity_resolution_to_neo4j,
)
from llm_client import LLMResult


class FakeAIClient:
    def __init__(self, outputs: list[dict]) -> None:
        self.outputs = list(outputs)
        self.calls: list[tuple[str, str]] = []
        self.config = SimpleNamespace(model="fixture-ai")

    def complete_json(self, *, task: str, prompt: str) -> LLMResult:
        self.calls.append((task, prompt))
        output = self.outputs.pop(0)
        return LLMResult(
            task=task,
            model="fixture-ai",
            prompt=prompt,
            output=output,
            raw_text=json.dumps(output, ensure_ascii=False),
        )


def _make_resolution_db(path) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            CREATE TABLE nodes (
              node_id TEXT PRIMARY KEY, node_type TEXT NOT NULL, label TEXT NOT NULL,
              title TEXT, year INTEGER, source TEXT, source_url TEXT,
              properties_json TEXT NOT NULL
            );
            CREATE TABLE edges (
              edge_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, target_id TEXT NOT NULL,
              relation_type TEXT NOT NULL, confidence REAL NOT NULL,
              evidence_json TEXT NOT NULL, properties_json TEXT NOT NULL
            );
            """
        )
        nodes = [
            ("paper:1", "paper", "论文一", {}),
            ("paper:2", "paper", "论文二", {}),
            ("author:a", "author", "张伟", {"source_code": "A-1"}),
            ("author:b", "author", "张 伟", {"source_code": "B-9"}),
            ("author:c", "author", "李明", {"source_code": "C-2"}),
            ("institution:x", "institution", "示例大学", {}),
        ]
        connection.executemany(
            "INSERT INTO nodes VALUES (?, ?, ?, NULL, NULL, 'test', '', ?)",
            [
                (node_id, node_type, label, json.dumps(props, ensure_ascii=False))
                for node_id, node_type, label, props in nodes
            ],
        )
        edges = [
            ("e1", "paper:1", "author:a", "AUTHORED_BY"),
            ("e2", "paper:2", "author:b", "AUTHORED_BY"),
            ("e3", "paper:1", "author:c", "AUTHORED_BY"),
            ("e4", "paper:2", "author:c", "AUTHORED_BY"),
            ("e5", "author:a", "institution:x", "AFFILIATED_WITH"),
            ("e6", "author:b", "institution:x", "AFFILIATED_WITH"),
        ]
        connection.executemany(
            "INSERT INTO edges VALUES (?, ?, ?, ?, 1.0, '{}', '{}')", edges
        )
        connection.commit()
    finally:
        connection.close()


def _make_ai_resolution_db(path) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            CREATE TABLE nodes (
              node_id TEXT PRIMARY KEY, node_type TEXT NOT NULL, label TEXT NOT NULL,
              title TEXT, year INTEGER, source TEXT, source_url TEXT,
              properties_json TEXT NOT NULL
            );
            CREATE TABLE edges (
              edge_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, target_id TEXT NOT NULL,
              relation_type TEXT NOT NULL, confidence REAL NOT NULL,
              evidence_json TEXT NOT NULL, properties_json TEXT NOT NULL
            );
            """
        )
        nodes = [
            ("paper:1", "paper", "论文一", 2019, {}),
            ("paper:2", "paper", "论文二", 2020, {}),
            ("author:cn", "author", "李明", None, {"source_code": "cn", "pinyin": "li ming"}),
            ("author:en", "author", "Li Ming", None, {"source_code": "en"}),
            ("author:helper", "author", "王芳", None, {}),
            ("institution:x", "institution", "共同大学", None, {}),
            ("institution:full", "institution", "北京大学", None, {"aliases": ["北大"]}),
            ("institution:short", "institution", "北大", None, {}),
        ]
        connection.executemany(
            "INSERT INTO nodes VALUES (?, ?, ?, NULL, ?, 'test', '', ?)",
            [
                (node_id, node_type, label, year, json.dumps(props, ensure_ascii=False))
                for node_id, node_type, label, year, props in nodes
            ],
        )
        edges = [
            ("e1", "paper:1", "author:cn", "AUTHORED_BY"),
            ("e2", "paper:2", "author:en", "AUTHORED_BY"),
            ("e3", "paper:1", "author:helper", "AUTHORED_BY"),
            ("e4", "paper:2", "author:helper", "AUTHORED_BY"),
            ("e5", "author:cn", "institution:x", "AFFILIATED_WITH"),
            ("e6", "author:en", "institution:x", "AFFILIATED_WITH"),
            ("e7", "author:helper", "institution:full", "AFFILIATED_WITH"),
            ("e8", "author:helper", "institution:short", "AFFILIATED_WITH"),
        ]
        connection.executemany(
            "INSERT INTO edges VALUES (?, ?, ?, ?, 1.0, '{}', '{}')", edges
        )
        connection.commit()
    finally:
        connection.close()


def test_strong_rules_create_auditable_canonical_link(tmp_path) -> None:
    db_path = tmp_path / "graph.db"
    _make_resolution_db(db_path)
    preview = generate_entity_resolution_candidates(
        db_path, entity_types=("author",), apply=False
    )
    assert preview["candidates_found"] == 1
    assert preview["candidates_preview"][0]["score"] == 0.9
    generate_entity_resolution_candidates(db_path, entity_types=("author",), apply=True)

    report = resolve_entities_automatically(db_path, apply=True)
    assert report["canonicalized"] == 1
    assert report["resolution_mode_counts"] == {"rule_strong_author_context": 1}
    status = entity_resolution_status(db_path)
    assert status["candidate_counts"] == {"canonicalized": 1}
    assert status["canonical_links"] == 1
    assert status["outcome_counts"] == {"canonicalized": 1}
    assert status["policy"]["human_review"] is False

    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        assert connection.execute("SELECT COUNT(*) FROM nodes").fetchone()[0] == 6
        assert connection.execute("SELECT COUNT(*) FROM edges").fetchone()[0] == 6
        resolved = connection.execute(
            "SELECT * FROM entity_resolved_members WHERE entity_id='author:b'"
        ).fetchone()
        assert resolved["canonical_id"] == "author:a"
        assert resolved["cluster_size"] == 2
        table_names = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "entity_resolution_decisions" not in table_names
        assert "entity_resolution_assessments" not in table_names
    finally:
        connection.close()

    cluster = entity_resolution_cluster_detail(db_path, "author:b")
    assert cluster["is_alias"] is True
    assert cluster["resolution_links"][0]["resolution_mode"] == "rule_strong_author_context"
    assert "reviewer" not in json.dumps(cluster)
    assert not hasattr(entity_resolution, "review_entity_resolution_candidate")


def test_two_ai_votes_replace_review_and_keep_uncertainty_separate(tmp_path) -> None:
    db_path = tmp_path / "graph.db"
    _make_ai_resolution_db(db_path)
    generated = generate_entity_resolution_candidates(db_path, apply=True)
    candidates = {
        tuple(sorted((row["left_id"], row["right_id"]))): row["candidate_id"]
        for row in generated["candidates_preview"]
    }
    author_id = candidates[("author:cn", "author:en")]
    institution_id = candidates[("institution:full", "institution:short")]

    def output(author_decision: str, institution_decision: str) -> dict:
        return {
            "decisions": [
                {
                    "candidate_id": author_id,
                    "decision": author_decision,
                    "confidence": 0.96,
                    "rationale": "shared affiliation and coauthor context",
                    "evidence_keys": ["left.institutions", "pair_evidence.shared_coauthors"],
                },
                {
                    "candidate_id": institution_id,
                    "decision": institution_decision,
                    "confidence": 0.92,
                    "rationale": "alias alone is not enough",
                    "evidence_keys": ["pair_evidence.match_strategies"],
                },
            ]
        }

    client = FakeAIClient(
        [output("same_entity", "same_entity"), output("same_entity", "insufficient")]
    )
    report = resolve_entities_automatically(
        db_path, llm_client=client, ai_votes=2, min_ai_confidence=0.9, apply=True
    )
    assert len(client.calls) == 2
    assert report["canonicalized"] == 1
    assert report["separated"] == 1
    assert report["resolution_mode_counts"] == {"ai_same": 1, "ai_uncertain": 1}
    status = entity_resolution_status(db_path)
    assert status["candidate_counts"] == {"canonicalized": 1, "separated": 1}
    assert status["canonical_links"] == 1
    assert status["latest_auto_run"]["ai_votes"] == 2
    assert all("reviewer" not in row for row in status["recent_outcomes"])


def test_hard_identifier_conflict_is_separated_without_calling_ai(tmp_path) -> None:
    db_path = tmp_path / "graph.db"
    _make_resolution_db(db_path)
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "UPDATE nodes SET properties_json=? WHERE node_id='author:a'",
            (json.dumps({"source_code": "A-1", "orcid": "0000-0001"}),),
        )
        connection.execute(
            "UPDATE nodes SET properties_json=? WHERE node_id='author:b'",
            (json.dumps({"source_code": "B-9", "orcid": "0000-0002"}),),
        )
        connection.commit()
    finally:
        connection.close()
    generate_entity_resolution_candidates(db_path, entity_types=("author",), apply=True)
    client = FakeAIClient([])
    report = resolve_entities_automatically(db_path, llm_client=client, apply=True)
    assert client.calls == []
    assert report["resolution_mode_counts"] == {"rule_conflict": 1}
    assert entity_resolution_status(db_path)["canonical_links"] == 0


def test_incremental_refresh_reopens_changed_or_obsoletes_removed_evidence(tmp_path) -> None:
    db_path = tmp_path / "graph.db"
    _make_resolution_db(db_path)
    generate_entity_resolution_candidates(db_path, entity_types=("author",), apply=True)
    resolve_entities_automatically(db_path, apply=True)
    connection = sqlite3.connect(db_path)
    try:
        connection.execute("UPDATE nodes SET label='张强' WHERE node_id='author:b'")
        connection.commit()
    finally:
        connection.close()
    refresh = generate_entity_resolution_candidates(
        db_path, entity_types=("author",), apply=True
    )
    assert refresh["candidates_found"] == 0
    assert entity_resolution_status(db_path)["candidate_counts"] == {"obsolete": 1}
    assert entity_resolution_status(db_path)["canonical_links"] == 0


def test_v2_review_tables_are_archived_and_links_migrated(tmp_path) -> None:
    db_path = tmp_path / "graph.db"
    _make_resolution_db(db_path)
    connection = sqlite3.connect(db_path)
    try:
        connection.executescript(
            """
            CREATE TABLE entity_resolution_candidates (
              candidate_id TEXT PRIMARY KEY,entity_type TEXT NOT NULL,left_id TEXT NOT NULL,
              right_id TEXT NOT NULL,normalized_label TEXT NOT NULL,score REAL NOT NULL,
              evidence_json TEXT NOT NULL,status TEXT NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,
              UNIQUE(left_id,right_id)
            );
            CREATE TABLE entity_resolution_decisions (
              decision_id TEXT PRIMARY KEY,candidate_id TEXT NOT NULL,decision TEXT NOT NULL,
              canonical_id TEXT,alias_id TEXT,reviewer TEXT NOT NULL,reason TEXT NOT NULL,created_at TEXT NOT NULL
            );
            CREATE TABLE entity_resolution_assessments (
              candidate_id TEXT PRIMARY KEY,assessment TEXT NOT NULL,rationale_json TEXT NOT NULL,
              policy_version TEXT NOT NULL,assessed_by TEXT NOT NULL,assessed_at TEXT NOT NULL
            );
            CREATE TABLE entity_canonical_map (
              entity_id TEXT PRIMARY KEY,canonical_id TEXT NOT NULL,candidate_id TEXT NOT NULL,
              decision_id TEXT NOT NULL,created_at TEXT NOT NULL
            );
            """
        )
        connection.execute(
            "INSERT INTO entity_resolution_candidates VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("candidate:legacy", "author", "author:a", "author:b", "张伟", 0.9, "{}", "accepted", "t", "t"),
        )
        connection.execute(
            "INSERT INTO entity_resolution_decisions VALUES(?,?,?,?,?,?,?,?)",
            ("decision:legacy", "candidate:legacy", "merge", "author:a", "author:b", "old-user", "old reason", "t"),
        )
        connection.execute(
            "INSERT INTO entity_canonical_map VALUES(?,?,?,?,?)",
            ("author:b", "author:a", "candidate:legacy", "decision:legacy", "t"),
        )
        ensure_entity_resolution_schema(connection)
        connection.commit()
        names = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "entity_resolution_decisions" not in names
        assert "entity_resolution_assessments" not in names
        assert "legacy_entity_resolution_decisions_v2" in names
        assert "outcome_id" in {
            row[1] for row in connection.execute("PRAGMA table_info(entity_canonical_map)")
        }
        assert connection.execute(
            "SELECT status FROM entity_resolution_candidates WHERE candidate_id='candidate:legacy'"
        ).fetchone()[0] == "canonicalized"
        assert connection.execute("SELECT COUNT(*) FROM entity_resolution_outcomes").fetchone()[0] == 1
    finally:
        connection.close()


def test_neo4j_sync_sets_identity_properties_without_relationship_changes(tmp_path) -> None:
    db_path = tmp_path / "graph.db"
    _make_resolution_db(db_path)
    generate_entity_resolution_candidates(db_path, entity_types=("author",), apply=True)
    resolve_entities_automatically(db_path, apply=True)

    class FakeClient:
        def __init__(self):
            self.calls = []

        def query(self, statement, parameters=None):
            self.calls.append((statement, parameters))
            return {}

        def rows(self, statement, parameters=None):
            return [{"supported_nodes": 4, "annotated_nodes": 4, "aliases": 1, "canonical_clusters": 1}]

    client = FakeClient()
    report = sync_entity_resolution_to_neo4j(db_path, client, batch_size=2, apply=True)
    assert report["verified"] is True
    assert report["topology_unchanged"] is True
    assert report["aliases"] == 1
    assert len(client.calls) == 2
