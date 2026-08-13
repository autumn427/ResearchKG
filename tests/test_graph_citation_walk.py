from __future__ import annotations

from entity_graph import build_entity_graph, write_entity_graph
from graph_citation_walk import graph_citation_walk
from graph_viewer import GraphViewerData
from llm_client import LLMResult


class FakeQAClient:
    def complete_json(self, *, task: str, prompt: str) -> LLMResult:
        return LLMResult(
            task=task,
            model="fake-qa",
            prompt=prompt,
            output={
                "answer": "LLM evidence-constrained answer.",
                "used_evidence_indexes": [1],
                "confidence_note": "test only",
            },
            raw_text='{"answer":"LLM evidence-constrained answer."}',
        )


def _database(tmp_path):
    papers = [
        {
            "paper_id": "p:seed",
            "title": "Seed Paper",
            "abstract": "Seed abstract.",
            "year": 2024,
            "references": ["p:base"],
            "venue": "Shared Venue",
            "topics": ["shared topic"],
            "raw": {"authors": [{"name": "甲"}]},
        },
        {
            "paper_id": "p:related",
            "title": "Related Paper",
            "abstract": "Related abstract.",
            "year": 2023,
            "references": ["p:ancestor"],
            "venue": "Shared Venue",
            "topics": ["shared topic"],
            "raw": {"authors": [{"name": "甲"}]},
        },
        {
            "paper_id": "p:ancestor",
            "title": "Ancestor Paper",
            "abstract": "Ancestor abstract.",
            "year": 2019,
            "venue": "Other Venue",
            "topics": ["ancestor topic"],
            "raw": {"authors": [{"name": "丙"}]},
        },
        {
            "paper_id": "p:base",
            "title": "Base Paper",
            "abstract": "Base abstract.",
            "year": 2020,
            "venue": "Shared Venue",
            "topics": ["shared topic"],
            "raw": {"authors": [{"name": "丁"}]},
        },
        {
            "paper_id": "p:contradiction",
            "title": "矛盾对立研究",
            "abstract": "中文概念测试。",
            "year": 2021,
            "venue": "Concept Venue",
            "raw": {"authors": [{"name": "戊"}]},
        },
    ]
    nodes, edges = build_entity_graph(papers)
    for edge in edges:
        if edge["relation_type"] == "CITES":
            edge["confidence"] = 0.9
            edge["evidence"] = {
                "matches": [{"raw_reference": f"Reference: {edge['target_id']}"}],
            }
            edge["properties"] = {"resolution_method": "test_exact"}
    write_entity_graph(tmp_path, nodes, edges)
    return tmp_path / "graph.db"


def test_graph_citation_walk_keeps_retrieval_and_citation_layers_distinct(tmp_path):
    database = _database(tmp_path)

    report = graph_citation_walk(
        database,
        paper_id="p:seed",
        graph_limit=2,
        citation_branching=2,
        direction="ancestors",
        include_text=False,
    )

    assert report["policy"]["layers"] == [
        "seed",
        "graph_retrieval",
        "citation_network",
    ]
    assert report["summary"]["seeds"] == 1
    assert report["summary"]["graph_retrieval_paths"] >= 1
    assert report["summary"]["citation_paths"] >= 1
    assert any(
        path["path_type"] == "graph_retrieval"
        and path["assertion_boundary"] == "retrieval_evidence_not_lineage"
        for path in report["paths"]
    )
    assert any(
        path["path_type"] == "citation_network"
        and path["assertion_boundary"] == "verified_citation_edge"
        and path["traversal"] == "ancestor"
        for path in report["paths"]
    )


def test_graph_citation_walk_can_select_seed_from_query(tmp_path):
    database = _database(tmp_path)

    report = graph_citation_walk(
        database,
        query="Seed Paper",
        seed_limit=1,
        graph_limit=1,
        citation_branching=1,
        include_text=False,
    )

    assert report["summary"]["seeds"] == 1
    assert report["nodes"][0]["walk_layer"] == "seed"


def test_qa_agent_can_trigger_graph_citation_walk(tmp_path):
    database = _database(tmp_path)
    graph_data = GraphViewerData(database)
    try:
        report = graph_data.qa("执行两层游走", node_id="p:seed", limit=2)
    finally:
        graph_data.close()

    assert report["intent"] == "walk"
    assert report["walk"]["summary"]["seeds"] == 1
    assert report["walk"]["summary"]["graph_retrieval_paths"] >= 1
    assert report["boundary"] == report["walk"]["assertion_boundary"]


def test_qa_agent_walk_can_be_enabled_explicitly(tmp_path):
    database = _database(tmp_path)
    graph_data = GraphViewerData(database)
    try:
        ordinary = graph_data.qa("这篇论文是什么", node_id="p:seed", limit=2)
        forced = graph_data.qa(
            "这篇论文是什么",
            node_id="p:seed",
            limit=2,
            force_walk=True,
        )
    finally:
        graph_data.close()

    assert ordinary["intent"] == "node"
    assert "walk" not in ordinary
    assert forced["intent"] == "walk"
    assert forced["walk"]["paper_id"] == "p:seed"
    assert forced["evidence"][0]["kind"] == "游走种子"
    assert "Seed Paper" in forced["evidence"][0]["title"]
    assert "摘要=" in forced["evidence"][0]["text"]
    assert any(
        any(name in item["title"] for name in {"Base Paper", "Related Paper"})
        for item in forced["evidence"][1:]
    )


def test_qa_agent_uses_llm_when_configured(tmp_path):
    database = _database(tmp_path)
    graph_data = GraphViewerData(database, qa_llm_client=FakeQAClient())
    try:
        report = graph_data.qa("这篇论文是什么", node_id="p:seed", limit=2)
    finally:
        graph_data.close()

    assert report["answer"] == "LLM evidence-constrained answer."
    assert report["deterministic_answer"]
    assert report["answer_mode"] == "llm_evidence_constrained"
    assert report["llm_model"] == "fake-qa"
    assert report["llm_mentioned_nodes"]
    assert report["llm_mentioned_nodes"][0]["evidence_index"] == 1
    assert report["llm_excluded_nodes"]


def test_qa_agent_rejects_weak_unselected_query(tmp_path):
    database = _database(tmp_path)
    graph_data = GraphViewerData(database)
    try:
        report = graph_data.qa("zzzz-no-such-researchkg-token", node_id="", limit=3)
    finally:
        graph_data.close()

    assert report["intent"] == "search"
    assert report["evidence"] == []
    assert "没有找到" in report["answer"] or "没有识别" in report["answer"]


def test_qa_agent_cjk_compound_query_uses_strong_subphrase(tmp_path):
    database = _database(tmp_path)
    graph_data = GraphViewerData(database)
    try:
        report = graph_data.qa("矛盾对立统一", node_id="", limit=3)
    finally:
        graph_data.close()

    assert report["intent"] == "node"
    assert report["nodes"][0]["node_type"] == "paper"
    assert "矛盾对立" in report["answer"]
