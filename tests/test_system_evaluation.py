from __future__ import annotations

import json
import sqlite3

from entity_graph import build_entity_graph, write_entity_graph
from system_evaluation import (
    evaluate_gold_cases,
    evaluate_researchkg,
    operational_quality_report,
    render_evaluation_markdown,
)


def test_citation_gate_is_configurable_without_hiding_delivery_target(tmp_path) -> None:
    nodes, edges = build_entity_graph(
        [
            {"paper_id": "p:source", "title": "Source", "year": 2022},
            {"paper_id": "p:target", "title": "Target", "year": 2020},
            {"paper_id": "p:isolated", "title": "Isolated", "year": 2021},
        ]
    )
    write_entity_graph(tmp_path, nodes, edges)
    db_path = tmp_path / "graph.db"
    with sqlite3.connect(db_path) as connection:
        connection.execute(
            "CREATE TABLE citation_resolution_audit("
            "resolution_id TEXT PRIMARY KEY,status TEXT,raw_reference TEXT)"
        )
        connection.execute(
            "INSERT INTO edges VALUES(?,?,?,?,?,?,?)",
            (
                "cite:gate", "p:source", "p:target", "CITES", 0.99,
                json.dumps({"matches": [{"raw_reference": "Target"}]}), "{}",
            ),
        )
        connection.commit()

    quality = operational_quality_report(
        db_path, citation_coverage_gate=0.60, citation_delivery_target=0.80
    )
    assert quality["quality_gates"]["citation_network_coverage_gate"] is True
    policy = quality["citations"]["coverage_policy"]
    assert policy["operational_gate"] == 0.60
    assert policy["operational_gate_met"] is True
    assert policy["delivery_target"] == 0.80
    assert policy["delivery_target_met"] is False
    assert policy["delivery_remaining_papers"] == 1


def test_operational_quality_supports_v3_entity_resolution_outcomes(tmp_path) -> None:
    nodes, edges = build_entity_graph(
        [{"paper_id": "p:one", "title": "One", "year": 2020}]
    )
    write_entity_graph(tmp_path, nodes, edges)
    db_path = tmp_path / "graph.db"
    with sqlite3.connect(db_path) as connection:
        connection.executescript(
            """
            CREATE TABLE entity_resolution_candidates(
              candidate_id TEXT PRIMARY KEY,status TEXT
            );
            CREATE TABLE entity_resolution_outcomes(
              outcome_id TEXT PRIMARY KEY,outcome TEXT
            );
            CREATE TABLE entity_resolution_current_outcomes(
              candidate_id TEXT PRIMARY KEY,outcome_id TEXT
            );
            CREATE TABLE entity_canonical_map(entity_id TEXT PRIMARY KEY);
            INSERT INTO entity_resolution_candidates VALUES('c:1','canonicalized');
            INSERT INTO entity_resolution_candidates VALUES('c:2','separated');
            INSERT INTO entity_resolution_outcomes VALUES('o:1','canonicalized');
            INSERT INTO entity_resolution_outcomes VALUES('o:2','insufficient');
            INSERT INTO entity_resolution_current_outcomes VALUES('c:1','o:1');
            INSERT INTO entity_resolution_current_outcomes VALUES('c:2','o:2');
            """
        )

    quality = operational_quality_report(db_path)
    entity = quality["entity_resolution"]
    assert entity["outcome_counts"] == {"canonicalized": 1, "insufficient": 1}
    assert entity["resolution_coverage"] == 1.0
    assert quality["quality_gates"]["entity_resolution_coverage_100pct"] is True

    gold_path = tmp_path / "entity-gold.jsonl"
    gold_path.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "case_id": "entity:v3:merge",
                        "task": "entity_resolution",
                        "candidate_id": "c:1",
                        "expected_decision": "merge",
                    }
                ),
                json.dumps(
                    {
                        "case_id": "entity:v3:defer",
                        "task": "entity_resolution",
                        "candidate_id": "c:2",
                        "expected_decision": "defer",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    gold = evaluate_gold_cases(db_path, gold_path)
    assert gold["task_metrics"]["entity_resolution"]["accuracy"] == 1.0


def test_operational_and_fixed_gold_evaluation(tmp_path) -> None:
    papers = [
        {"paper_id": "p:old", "title": "旧论文", "abstract": "基础研究", "year": 2020},
        {"paper_id": "p:new", "title": "新论文", "abstract": "采用问卷调查", "year": 2022},
    ]
    nodes, edges = build_entity_graph(papers)
    write_entity_graph(tmp_path, nodes, edges)
    db_path = tmp_path / "graph.db"
    connection = sqlite3.connect(db_path)
    try:
        connection.executescript(
            """
            CREATE TABLE citation_resolution_audit(
              resolution_id TEXT PRIMARY KEY,source_paper_id TEXT,raw_reference TEXT,
              status TEXT,target_paper_id TEXT,match_method TEXT,confidence REAL,created_at TEXT
            );
            CREATE TABLE entity_resolution_candidates(
              candidate_id TEXT PRIMARY KEY,status TEXT
            );
            CREATE TABLE paper_dimension_labels(
              label_id TEXT PRIMARY KEY,paper_id TEXT,dimension_type TEXT,label TEXT,
              evidence_text TEXT,evidence_path TEXT,rule_id TEXT,content_sha256 TEXT,status TEXT
            );
            """
        )
        connection.execute(
            "INSERT INTO edges VALUES(?,?,?,?,?,?,?)",
            (
                "cite:1", "p:new", "p:old", "CITES", 0.99,
                json.dumps({"matches": [{"raw_reference": "旧论文"}]}), "{}",
            ),
        )
        connection.execute(
            "INSERT INTO citation_resolution_audit VALUES(?,?,?,?,?,?,?,?)",
            ("r:1", "p:new", "旧论文", "resolved", "p:old", "exact", 0.99, "2026-01-01"),
        )
        connection.execute(
            "INSERT INTO citation_resolution_audit VALUES(?,?,?,?,?,?,?,?)",
            ("r:2", "p:new", "未收录专著[M]", "unresolved", None, "", 0.0, "2026-01-01"),
        )
        connection.execute(
            "INSERT INTO entity_resolution_candidates VALUES('candidate:1','pending')"
        )
        connection.execute(
            "INSERT INTO paper_dimension_labels VALUES(?,?,?,?,?,?,?,?,?)",
            ("label:1", "p:new", "method", "问卷调查", "采用问卷调查", "abstract", "method.survey", "abc", "active"),
        )
        connection.commit()
    finally:
        connection.close()

    gold_path = tmp_path / "gold.jsonl"
    gold_cases = [
        {
            "case_id": "citation:1",
            "task": "citation_resolution",
            "source_paper_id": "p:new",
            "raw_reference": "旧论文",
            "expected_status": "resolved",
            "expected_target_paper_id": "p:old",
        },
        {
            "case_id": "entity:1",
            "task": "entity_resolution",
            "candidate_id": "candidate:1",
            "expected_decision": "defer",
        },
        {
            "case_id": "citation:negative:1",
            "task": "citation_resolution",
            "source_paper_id": "p:new",
            "raw_reference": "未收录专著[M]",
            "expected_status": "unresolved",
            "expected_target_paper_id": None,
        },
        {
            "case_id": "dimension:1",
            "task": "dimension_labels",
            "paper_id": "p:new",
            "required_labels": [{"dimension_type": "method", "label": "问卷调查"}],
            "forbidden_labels": [{"dimension_type": "method", "label": "案例研究"}],
        },
    ]
    gold_path.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in gold_cases),
        encoding="utf-8",
    )
    report = evaluate_researchkg(db_path, gold_path=gold_path)
    quality = report["operational_quality"]
    assert quality["graph"]["orphan_sources"] == 0
    assert quality["citations"]["raw_evidence_coverage"] == 1.0
    assert quality["citations"]["chronology_violations"] == 0
    metrics = report["gold_evaluation"]["task_metrics"]
    citation_metrics = metrics["citation_resolution"]
    assert citation_metrics["exact_case_accuracy"] == 1.0
    assert citation_metrics["resolved_precision"] == 1.0
    assert citation_metrics["resolved_recall"] == 1.0
    assert citation_metrics["negative_cases"] == 1
    assert quality["citations"]["reference_types"]["book"]["audited"] == 1
    assert metrics["entity_resolution"]["accuracy"] == 1.0
    assert metrics["dimension_labels"]["exact_case_accuracy"] == 1.0
    assert "全库质量门禁" in render_evaluation_markdown(report)


def test_retrieval_evaluation_records_query_policy_version(monkeypatch, tmp_path) -> None:
    nodes, edges = build_entity_graph(
        [{"paper_id": "p:one", "title": "共同富裕", "abstract": "收入分配"}]
    )
    write_entity_graph(tmp_path, nodes, edges)
    db_path = tmp_path / "graph.db"
    gold_path = tmp_path / "gold.jsonl"
    gold_path.write_text(
        json.dumps(
            {
                "case_id": "retrieval:version",
                "task": "retrieval",
                "query": "共同富裕与收入分配",
                "k": 10,
                "relevant_paper_ids": ["p:one"],
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    class FakeSemanticIndex:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def search_query(self, _query, *, limit, connection):
            assert limit == 10
            assert connection is not None
            return [
                {
                    "node_id": "p:one",
                    "query_retrieval_version": "researchkg.semantic_query.v2",
                }
            ]

    monkeypatch.setattr("system_evaluation.SemanticPaperIndex", FakeSemanticIndex)
    report = evaluate_gold_cases(
        db_path,
        gold_path,
        semantic_model_path=tmp_path / "fake-model",
    )

    result = report["case_results"][0]
    assert result["retrieval_version"] == "researchkg.semantic_query.v2"
    assert report["task_metrics"]["retrieval"]["retrieval_versions"] == [
        "researchkg.semantic_query.v2"
    ]
