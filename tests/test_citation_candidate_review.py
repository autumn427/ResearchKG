from __future__ import annotations

import sqlite3

from citation_candidate_review import audit_unresolved_citation_candidates


def test_candidate_audit_creates_review_queue_without_edges(tmp_path):
    db = tmp_path / "graph.db"
    connection = sqlite3.connect(db)
    connection.executescript(
        """
        CREATE TABLE nodes(
          node_id TEXT PRIMARY KEY,node_type TEXT NOT NULL,label TEXT NOT NULL,
          title TEXT,year INTEGER,source TEXT,source_url TEXT,properties_json TEXT NOT NULL
        );
        CREATE TABLE edges(
          edge_id TEXT PRIMARY KEY,source_id TEXT NOT NULL,target_id TEXT NOT NULL,
          relation_type TEXT NOT NULL,confidence REAL NOT NULL,
          evidence_json TEXT NOT NULL,properties_json TEXT NOT NULL
        );
        CREATE TABLE citation_resolution_audit(
          resolution_id TEXT PRIMARY KEY,source_paper_id TEXT NOT NULL,
          reference_ordinal INTEGER NOT NULL,raw_reference TEXT NOT NULL,status TEXT NOT NULL
        );
        """
    )
    connection.executemany(
        "INSERT INTO nodes VALUES(?,?,?,?,?,?,?,?)",
        [
            ("p:source", "paper", "源论文", "源论文", 2022, "test", None, "{}"),
            (
                "p:target",
                "paper",
                "数字经济发展与制造业转型升级的影响机制研究",
                "数字经济发展与制造业转型升级的影响机制研究",
                2020,
                "test",
                None,
                "{}",
            ),
            ("a:zhang", "author", "张三", None, None, "test", None, "{}"),
            ("v:econ", "venue", "经济研究", None, None, "test", None, "{}"),
        ],
    )
    connection.executemany(
        "INSERT INTO edges VALUES(?,?,?,?,?,?,?)",
        [
            ("e:author", "p:target", "a:zhang", "AUTHORED_BY", 1.0, "{}", "{}"),
            ("e:venue", "p:target", "v:econ", "PUBLISHED_IN", 1.0, "{}", "{}"),
        ],
    )
    connection.execute(
        "INSERT INTO citation_resolution_audit VALUES(?,?,?,?,?)",
        (
            "r:1",
            "p:source",
            1,
            "[1]张三.数字经济发展与制造业转型升级影响机制研究[J].经济研究，2020.",
            "unresolved",
        ),
    )
    connection.commit()
    connection.close()

    report = audit_unresolved_citation_candidates(db, limit=10)

    assert report["unresolved_scanned"] == 1
    assert report["review_candidates_found"] == 1
    assert report["tier_counts"] == {"high": 1}
    assert report["automatic_edges_created"] == 0
    candidate = report["candidates"][0]
    assert candidate["candidate_paper_id"] == "p:target"
    assert candidate["year_match"] is True
    assert candidate["author_match"] is True
    assert candidate["venue_match"] is True
    assert candidate["automatic_edge_created"] is False

    with sqlite3.connect(db) as check:
        assert check.execute(
            "SELECT COUNT(*) FROM edges WHERE relation_type='CITES'"
        ).fetchone()[0] == 0
