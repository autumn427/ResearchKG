from __future__ import annotations

import json
from pathlib import Path

from cli import main
from fileio import iter_jsonl
from lineage_graph import PAPER_RELATION_TYPES, graph_from_profiles
from paper_attach import attach_papers
from paper_profile import build_paper_profile, load_papers
from provenance_schema import load_dimensions


def _write_jsonl(path: Path, rows: list[dict[str, object]]) -> None:
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")


def test_default_schema_uses_provenance_dimensions() -> None:
    dimensions = load_dimensions()
    assert {"research_field", "method", "research_school", "industry", "academic_lineage", "innovation_type"} <= {
        row.dimension_id for row in dimensions
    }


def test_paper_profile_labels_dimensions_from_paper_text() -> None:
    paper = load_papers(Path(__file__).parent / "fixtures" / "papers.jsonl")[0]
    profile = build_paper_profile(paper)
    by_dimension = {row.dimension_id: row for row in profile.dimension_labels}
    assert by_dimension["method"].label == "large_language_models"
    assert by_dimension["industry"].label == "research_infrastructure"
    assert by_dimension["innovation_type"].label in {"method_innovation", "theory_or_framework"}
    assert by_dimension["method"].evidence[0].quote


def test_graph_from_profiles_uses_lineage_relation_types() -> None:
    profiles = [build_paper_profile(paper) for paper in load_papers(Path(__file__).parent / "fixtures" / "papers.jsonl")]
    nodes, edges = graph_from_profiles(profiles)
    assert any(node.node_type == "paper" for node in nodes)
    assert any(edge.relation_type == "uses_method" for edge in edges)
    assert {edge.relation_type for edge in edges} <= PAPER_RELATION_TYPES


def test_attach_paper_writes_report_and_graph(tmp_path: Path) -> None:
    papers_path = tmp_path / "papers.jsonl"
    _write_jsonl(
        papers_path,
        [
            {
                "paper_id": "new1",
                "title": "A large language model knowledge graph for paper discovery",
                "abstract": "We introduce a large language model method for scientific discovery and literature knowledge graph construction.",
                "year": 2026,
                "keywords": ["large language model", "knowledge graph", "scientific discovery"],
            }
        ],
    )
    reports = attach_papers(papers_path, graph_root=tmp_path / "run")
    assert reports[0]["attached_edge_ids"]
    assert (tmp_path / "run" / "graph" / "nodes.jsonl").exists()
    assert (tmp_path / "run" / "attached" / "new1" / "attached_paper_report.html").exists()


def test_cli_profile_and_build_graph(tmp_path: Path) -> None:
    papers_path = Path(__file__).parent / "fixtures" / "papers.jsonl"
    profiles_path = tmp_path / "profiles.jsonl"
    assert main(["profile-papers", "--papers", str(papers_path), "--output", str(profiles_path)]) == 0
    assert len(list(iter_jsonl(profiles_path))) == 2
    assert main(["build-graph", "--profiles", str(profiles_path), "--output-root", str(tmp_path / "graph")]) == 0
    assert (tmp_path / "graph" / "graph" / "edges.jsonl").exists()
