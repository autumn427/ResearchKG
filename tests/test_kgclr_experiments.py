from __future__ import annotations

import json
import sqlite3

import pytest

from kgclr_experiments import (
    Group,
    Topic,
    _catalog_fingerprint,
    _execute_group,
    aggregate_records,
    build_plan,
    candidate_metrics,
    estimate_max_api_calls,
    groups_from_config,
    rehydrate_frozen_evidence,
    run_experiment,
)
from llm_client import LLMResult


class FakeClient:
    def __init__(self, output):
        self.output = output

    def complete_json(self, *, task, prompt):
        output = self.output(task, prompt) if callable(self.output) else self.output
        return LLMResult(
            task=task,
            model="fake-model",
            prompt=prompt,
            output=output,
            raw_text=json.dumps(output, ensure_ascii=False),
        )


def _sections(with_citations=True):
    c = "[P1]" if with_citations else ""
    citations = ["P1"] if with_citations else []
    return {
        "title": "测试综述",
        "overview": f"总体发现{c}",
        "scope_and_method": "测试范围",
        "key_findings": [f"发现一{c}", f"发现二{c}", f"发现三{c}"],
        "thematic_synthesis": [
            {"title": "主题一", "narrative": f"综合一{c}", "citations": citations},
            {"title": "主题二", "narrative": f"综合二{c}", "citations": citations},
        ],
        "development_stages": [
            {"title": "阶段一", "period": "早期", "narrative": f"阶段一{c}", "citations": citations},
            {"title": "阶段二", "period": "近期", "narrative": f"阶段二{c}", "citations": citations},
        ],
        "debates": [],
        "research_gaps": [f"缺口一{c}", f"缺口二{c}"],
        "conclusions": f"结论{c}",
        "limitations": ["仅供测试"],
    }


def _review(hard_failures=None, score=80):
    return {
        "decision": "revise",
        "score_total": score,
        "subscores": {
            "evidence_faithfulness": 24,
            "synthesis_completeness": 20,
            "academic_rigor": 16,
            "structure_readability": 12,
            "citation_traceability": 8,
        },
        "hard_failures": hard_failures or [],
        "strengths": [],
        "issues": [],
        "revision_instructions": [],
        "summary": "测试评审",
    }


def _catalog():
    return [
        {
            "evidence_id": "P1",
            "paper_id": "paper-1",
            "title": "论文一",
            "year": 2022,
            "abstract": "摘要",
            "claims": [{"claim_text": "观点"}],
            "verified_citation": True,
            "selection_evidence": [],
        },
        {
            "evidence_id": "P2",
            "paper_id": "paper-2",
            "title": "论文二",
            "year": 2023,
            "abstract": "摘要",
            "claims": [{"claim_text": "观点"}],
            "verified_citation": False,
            "selection_evidence": [],
        },
    ]


def _trace():
    return {
        "input": {"query": "测试", "paper_id": None},
        "parameters": {},
        "summary": {"selected_papers": 2},
        "timeline": [
            {
                "node_id": "paper-1",
                "title": "论文一",
                "year": 2022,
                "source": "期刊",
                "source_url": "",
                "abstract": "摘要",
                "claims": [{"claim_text": "观点"}],
                "path_score": 1.0,
                "depth": 0,
            },
            {
                "node_id": "paper-2",
                "title": "论文二",
                "year": 2023,
                "source": "期刊",
                "source_url": "",
                "abstract": "摘要",
                "claims": [{"claim_text": "观点"}],
                "path_score": 0.8,
                "depth": 1,
            },
        ],
        "walk_edges": [
            {
                "target_id": "paper-2",
                "verified_citation": False,
                "selection_evidence": [],
            }
        ],
        "boundaries": [],
    }


def test_full_matrix_maximum_is_255_calls():
    groups = [
        Group("A", "prompt_only", "A"),
        Group("B", "flat_rag", "B"),
        Group("C", "kg_no_review", "C"),
        Group("D", "kg_review_loop", "D", rounds=5),
    ]
    result = estimate_max_api_calls(
        groups,
        topic_count=5,
        repetitions=3,
        common_evaluator=True,
    )
    assert result["per_topic_repeat"] == 17
    assert result["maximum_calls"] == 255


def test_plan_resolves_configured_topics_and_metrics(tmp_path):
    topic_file = tmp_path / "topics.jsonl"
    topic_file.write_text(
        '{"topic_id":"t1","query":"主题一"}\n{"topic_id":"t2","query":"主题二"}\n',
        encoding="utf-8",
    )
    config = {
        "_config_dir": str(tmp_path),
        "topics_path": "topics.jsonl",
        "topic_ids": ["t2"],
        "repetitions": 3,
        "llm": {"model": "best-model-v1"},
        "groups": [
            {"group_id": "A", "method": "prompt_only", "label": "A"},
            {"group_id": "D", "method": "kg_review_loop", "label": "D", "rounds": 5},
        ],
    }
    plan = build_plan(config)
    assert [row["topic_id"] for row in plan["topics"]] == ["t2"]
    assert plan["api_call_estimate"]["maximum_calls"] == 39
    assert plan["model_selection"]["configured_default"] == "best-model-v1"
    assert "claim_support_precision" in plan["human_only_metrics"]


def test_unknown_method_is_rejected():
    with pytest.raises(ValueError, match="unsupported experiment method"):
        groups_from_config({"groups": [{"method": "made_up"}]})


def test_candidate_metrics_separate_whitelist_from_semantic_support():
    audit = {
        "used_evidence_ids": ["P1"],
        "evidence_coverage_ratio": 0.5,
        "unsupported_evidence_ids": [],
        "hard_failures": [],
    }
    evaluation = {
        "score_total": 80,
        "subscores": {},
        "hard_failures": [],
        "publishable": False,
    }
    result = candidate_metrics(_sections(), _catalog(), audit, evaluation)
    assert result["unsupported_evidence_id_rate"] == 0
    assert result["verified_citation_usage_share"] == 1
    assert result["semantic_claim_support_status"] == "requires_blinded_human_review"


def test_prompt_only_baseline_is_recorded_as_machine_invalid():
    generator = FakeClient(_sections(with_citations=False))
    evaluator = FakeClient(_review(hard_failures=["缺少可追溯引文"]))
    record = _execute_group(
        Topic("t1", "测试"),
        Group("A", "prompt_only", "A"),
        repetition=1,
        graph_trace=_trace(),
        flat_trace=_trace(),
        generator=generator,
        reviewer=FakeClient(_review()),
        evaluator=evaluator,
        threshold=85,
        common_evaluator=True,
    )
    assert record["machine_valid"] is False
    assert "lacks inline evidence" in record["validation_error"]
    assert record["evaluation"]["score_total"] == 59
    assert record["metrics"]["hard_failure_count"] == 1


def test_catalog_fingerprint_is_stable_and_order_sensitive():
    catalog = _catalog()
    assert _catalog_fingerprint(catalog) == _catalog_fingerprint(list(catalog))
    assert _catalog_fingerprint(catalog) != _catalog_fingerprint(list(reversed(catalog)))


def test_aggregate_records_uses_run_level_denominators():
    base = {
        "topic": {"topic_id": "t1", "query": "测试"},
        "group": {"group_id": "D", "label": "完整KGCLR", "method": "kg_review_loop"},
        "evaluation": {"score_total": 88},
        "metrics": {
            "evaluation_score_total": 88,
            "evidence_coverage_ratio": 0.8,
            "unsupported_evidence_id_rate": 0,
            "hard_failure_count": 0,
            "publishable_without_hard_failure": True,
        },
        "machine_valid": True,
        "api_calls": 3,
        "duration_seconds": 10,
        "estimated_tokens": 100,
    }
    result = aggregate_records([base, {**base, "machine_valid": False}])[0]
    assert result["runs"] == 2
    assert result["machine_valid_rate"] == 0.5
    assert result["publishable_without_hard_failure_rate"] == 1


def test_api_budget_blocks_before_model_or_index_initialization(tmp_path):
    topics = tmp_path / "topics.jsonl"
    topics.write_text('{"topic_id":"t1","query":"主题"}\n', encoding="utf-8")
    config = {
        "_config_dir": str(tmp_path),
        "topics_path": str(topics),
        "db_path": str(tmp_path / "missing.db"),
        "semantic_model_path": str(tmp_path / "missing-model"),
        "repetitions": 1,
        "max_api_calls": 1,
        "groups": [
            {"group_id": "D", "method": "kg_review_loop", "label": "D", "rounds": 5}
        ],
    }
    fake = FakeClient(_sections())
    with pytest.raises(RuntimeError, match="exceed configured hard budget"):
        run_experiment(
            config,
            generator_client=fake,
            reviewer_client=fake,
            evaluator_client=fake,
            output_dir=tmp_path / "out",
        )


def test_rehydrate_frozen_evidence_preserves_fingerprints_and_cites(tmp_path):
    db_path = tmp_path / "graph.db"
    connection = sqlite3.connect(db_path)
    connection.executescript(
        """
        CREATE TABLE nodes (
          node_id TEXT PRIMARY KEY, node_type TEXT NOT NULL, label TEXT NOT NULL,
          title TEXT, year INTEGER, source TEXT, source_url TEXT, properties_json TEXT NOT NULL
        );
        CREATE TABLE edges (
          edge_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, target_id TEXT NOT NULL,
          relation_type TEXT NOT NULL, confidence REAL NOT NULL,
          evidence_json TEXT NOT NULL, properties_json TEXT NOT NULL
        );
        INSERT INTO nodes VALUES
          ('paper-1','paper','论文一','论文一',2022,'期刊','', '{"abstract":"摘要一"}'),
          ('paper-2','paper','论文二','论文二',2023,'期刊','', '{"abstract":"摘要二"}');
        INSERT INTO edges VALUES
          ('edge-1','paper-1','paper-2','CITES',1.0,'{}','{}');
        """
    )
    connection.commit()
    connection.close()
    topic = Topic("t1", "测试")
    graph_part = {
        "trace_summary": {"selected_papers": 2},
        "papers": [
            {"evidence_id": "P1", "paper_id": "paper-1", "title": "论文一", "year": 2022, "verified_citation": False},
            {"evidence_id": "P2", "paper_id": "paper-2", "title": "论文二", "year": 2023, "verified_citation": True},
        ],
    }
    flat_part = {
        "trace_summary": {"selected_papers": 2},
        "papers": [
            {"evidence_id": "P1", "paper_id": "paper-1", "title": "论文一", "year": 2022, "verified_citation": False},
            {"evidence_id": "P2", "paper_id": "paper-2", "title": "论文二", "year": 2023, "verified_citation": False},
        ],
    }
    graph_part["fingerprint"] = _catalog_fingerprint(graph_part["papers"])
    flat_part["fingerprint"] = _catalog_fingerprint(flat_part["papers"])
    graph, flat = rehydrate_frozen_evidence(
        db_path,
        topic=topic,
        frozen_manifest={"topic": topic.__dict__, "graph": graph_part, "flat_rag": flat_part},
        claim_limit=3,
    )
    assert graph["walk_edges"][0]["selection_evidence"][0]["relation_type"] == "CITES"
    assert graph["summary"]["rehydrated_from_frozen_manifest"] is True
    assert flat["walk_edges"] == []
