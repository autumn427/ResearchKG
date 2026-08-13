from __future__ import annotations

from entity_graph import build_entity_graph, write_entity_graph
from opinion_trace_agent import _query_relevance, render_trace_markdown, trace_opinion


def _papers() -> list[dict]:
    return [
        {
            "paper_id": "p:early",
            "title": "数字治理的早期制度基础",
            "abstract": "研究发现数字治理依赖制度协调与公共参与。",
            "year": 2019,
            "venue": "治理研究",
            "keywords": ["数字治理"],
            "raw": {"authors": [{"name": "甲", "institution": "治理大学"}]},
        },
        {
            "paper_id": "p:later",
            "title": "数字治理的协同演化",
            "abstract": "研究表明数字治理的协同机制提升了公共服务能力。",
            "year": 2023,
            "venue": "治理研究",
            "keywords": ["数字治理"],
            "raw": {"authors": [{"name": "甲", "institution": "治理大学"}]},
            "references": ["p:early"],
        },
        {
            "paper_id": "p:other",
            "title": "海洋档案整理",
            "abstract": "讨论海洋档案目录。",
            "year": 2022,
            "venue": "档案研究",
            "raw": {"authors": [{"name": "乙", "institution": "档案学院"}]},
        },
    ]


def test_trace_from_paper_is_bounded_and_explainable(tmp_path):
    nodes, edges = build_entity_graph(_papers())
    write_entity_graph(tmp_path, nodes, edges)
    report = trace_opinion(
        tmp_path / "graph.db",
        paper_id="p:early",
        depth=2,
        branching=2,
        max_nodes=6,
    )

    assert report["summary"]["seed_papers"] == 1
    assert {row["node_id"] for row in report["timeline"]} == {"p:early", "p:later"}
    assert report["walk_edges"][0]["selection_evidence"]
    assert report["walk_edges"][0]["verified_citation"] is True
    assert report["walk_edges"][0]["normalized_edge_score"] == 1.0
    assert report["summary"]["verified_citation_edges"] == 1
    assert report["paths"] == [["p:early", "p:later"]]
    assert any("not citation" in boundary for boundary in report["boundaries"])


def test_trace_from_query_renders_reviewable_markdown(tmp_path):
    nodes, edges = build_entity_graph(_papers())
    write_entity_graph(tmp_path, nodes, edges)
    report = trace_opinion(
        tmp_path / "graph.db",
        query="数字治理",
        depth=1,
        branching=1,
        max_nodes=5,
    )
    markdown = render_trace_markdown(report)

    assert report["summary"]["seed_papers"] == 2
    assert "p:other" not in {row["node_id"] for row in report["timeline"]}
    assert all(
        edge["query_anchor_relevance"] >= 0.5 for edge in report["walk_edges"]
    )
    assert "学术观点溯源报告" in markdown
    assert "数字治理的早期制度基础" in markdown
    assert "判定边界" in markdown


def test_query_relevance_does_not_reduce_four_character_concept_to_generic_suffix():
    assert _query_relevance("数字经济", {"title": "碳税对宏观经济的影响"}) == 0.0
    assert _query_relevance("数字经济", {"title": "数字经济理论体系"}) == 1.0


def test_context_budget_prunes_deep_expansion_and_reports_reason(tmp_path):
    papers = _papers()
    papers[0]["abstract"] = "研究发现，" + "制度协调促进数字治理。" * 120
    papers[1]["abstract"] = "研究表明，" + "协同机制提升公共服务。" * 120
    nodes, edges = build_entity_graph(papers)
    write_entity_graph(tmp_path, nodes, edges)

    report = trace_opinion(
        tmp_path / "graph.db",
        paper_id="p:early",
        depth=3,
        branching=4,
        max_nodes=20,
        max_context_chars=2000,
        min_path_score=0.0,
    )

    assert report["summary"]["selected_papers"] == 1
    assert report["summary"]["context_chars_used"] <= 2000
    assert report["summary"]["pruned_by_reason"]["context_budget"] >= 1
    assert report["parameters"]["max_context_chars"] == 2000
