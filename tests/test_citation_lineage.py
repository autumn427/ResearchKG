from __future__ import annotations

from citation_lineage import audit_citation_lineage, trace_citation_lineage
from entity_graph import build_entity_graph, write_entity_graph


def _database(tmp_path):
    papers = [
        {
            "paper_id": "p:early",
            "title": "早期理论",
            "year": 2018,
            "venue": "理论期刊",
            "raw": {"authors": [{"name": "甲"}]},
        },
        {
            "paper_id": "p:middle",
            "title": "中期发展",
            "year": 2020,
            "venue": "理论期刊",
            "references": ["p:early"],
            "raw": {"authors": [{"name": "乙"}]},
        },
        {
            "paper_id": "p:sibling",
            "title": "并行发展",
            "year": 2021,
            "venue": "应用期刊",
            "references": ["p:early"],
            "raw": {"authors": [{"name": "丙"}]},
        },
        {
            "paper_id": "p:late",
            "title": "后续演化",
            "year": 2023,
            "venue": "理论期刊",
            "references": ["p:middle"],
            "raw": {"authors": [{"name": "丁"}]},
        },
        {
            "paper_id": "p:isolated",
            "title": "无引用论文",
            "year": 2022,
            "venue": "其他期刊",
            "raw": {"authors": [{"name": "戊"}]},
        },
    ]
    nodes, edges = build_entity_graph(papers)
    for edge in edges:
        if edge["relation_type"] != "CITES":
            continue
        edge["confidence"] = 0.99
        edge["evidence"] = {
            "provenance": "test_reference_v1",
            "matches": [
                {
                    "raw_reference": f"参考文献：{edge['target_id']}",
                    "reference_ordinal": 1,
                }
            ],
        }
        edge["properties"] = {
            "resolution_method": "exact_title_in_reference",
            "resolution_methods": ["exact_title_in_reference"],
            "reference_ordinals": [1],
        }
    write_entity_graph(tmp_path, nodes, edges)
    return tmp_path / "graph.db"


def test_trace_citation_ancestors_retains_paths_and_evidence(tmp_path):
    database = _database(tmp_path)
    report = trace_citation_lineage(
        database,
        "p:late",
        direction="ancestors",
        depth=2,
        branching=5,
    )

    assert {row["node_id"] for row in report["nodes"]} == {
        "p:late",
        "p:middle",
        "p:early",
    }
    assert report["summary"] == {
        "nodes": 3,
        "edges": 2,
        "ancestors": 2,
        "descendants": 0,
        "mixed": 0,
        "max_depth_reached": 2,
        "truncated": False,
    }
    assert all(edge["traversal"] == "ancestor" for edge in report["edges"])
    assert all(edge["raw_references"] for edge in report["edges"])


def test_trace_descendants_does_not_zigzag_into_sibling_branch(tmp_path):
    database = _database(tmp_path)
    descendants = trace_citation_lineage(
        database,
        "p:middle",
        direction="descendants",
        depth=2,
        branching=5,
    )
    both = trace_citation_lineage(
        database,
        "p:middle",
        direction="both",
        depth=2,
        branching=5,
    )

    assert {row["node_id"] for row in descendants["nodes"]} == {"p:middle", "p:late"}
    assert {row["node_id"] for row in both["nodes"]} == {
        "p:early",
        "p:middle",
        "p:late",
    }
    assert "p:sibling" not in {row["node_id"] for row in both["nodes"]}


def test_citation_lineage_audit_reports_coverage_and_quality(tmp_path):
    database = _database(tmp_path)
    report = audit_citation_lineage(database, top_limit=3)

    assert report["papers"] == 5
    assert report["citation_edges"] == 3
    assert report["coverage"]["papers_in_citation_network"] == 4
    assert report["coverage"]["papers_outside_citation_network"] == 1
    assert report["weak_connectivity"]["components"] == 1
    assert report["weak_connectivity"]["largest_component_papers"] == 4
    assert report["quality"]["chronology_violations"] == 0
    assert report["quality"]["edges_missing_raw_evidence"] == 0
    assert report["top_cited"][0]["node_id"] == "p:early"
    assert report["top_cited"][0]["degree"] == 2
