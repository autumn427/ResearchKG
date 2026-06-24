from __future__ import annotations

import json
from pathlib import Path

import pytest

from cli import main
from fileio import iter_jsonl
from lineage_graph import PAPER_RELATION_TYPES, graph_from_profiles
from llm_client import LLMResult
from paper_attach import attach_papers
from paper_profile import build_paper_profile, load_papers
from paper_profile_llm import build_paper_profile_with_llm
from provenance_schema import load_dimensions
from schema_versions import PAPER_PROFILE_SCHEMA_VERSION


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
    assert profile.to_record()["schema_version"] == PAPER_PROFILE_SCHEMA_VERSION
    by_dimension = {row.dimension_id: row for row in profile.dimension_labels}
    assert by_dimension["method"].label == "large_language_models"
    assert by_dimension["industry"].label == "research_infrastructure"
    assert by_dimension["innovation_type"].label in {"method_innovation", "theory_or_framework"}
    assert by_dimension["method"].evidence[0].quote


def test_paper_input_contract_rejects_missing_text(tmp_path: Path) -> None:
    papers_path = tmp_path / "bad.jsonl"
    _write_jsonl(papers_path, [{"paper_id": "bad", "title": "Missing text"}])
    with pytest.raises(ValueError, match="requires abstract"):
        load_papers(papers_path)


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


def test_llm_profile_extractor_uses_model_output() -> None:
    paper = load_papers(Path(__file__).parent / "fixtures" / "papers.jsonl")[0]
    client = FakeLLMClient(
        {
            "summary": "LLM summary",
            "contributions": ["Builds a literature knowledge graph."],
            "dimension_labels": [
                {
                    "dimension_id": "method",
                    "label": "large_language_models",
                    "confidence": 0.91,
                    "evidence": [
                        {
                            "source": "abstract",
                            "quote": "We introduce a large language model agent that builds a literature knowledge graph for scientific discovery and paper search.",
                            "rationale": "Direct method statement.",
                        }
                    ],
                    "rejected_alternatives": [{"label": "graph_methods", "reason": "Graph is the constructed artifact, not the primary method."}],
                }
            ],
            "entities": [{"name": "large language model agent", "entity_type": "method", "evidence_quote": "large language model agent"}],
        }
    )
    profile, record = build_paper_profile_with_llm(paper, dimensions=load_dimensions(), client=client)
    by_dimension = {row.dimension_id: row for row in profile.dimension_labels}
    assert record.task == "paper_profile_extraction"
    assert profile.metadata["profile_builder"] == "llm"
    assert by_dimension["method"].label == "large_language_models"
    assert by_dimension["method"].rejected_alternatives[0]["label"] == "graph_methods"
    assert by_dimension["industry"].label == "unknown"


def test_llm_profile_rejects_non_substring_evidence() -> None:
    paper = load_papers(Path(__file__).parent / "fixtures" / "papers.jsonl")[0]
    client = FakeLLMClient(
        {
            "summary": "LLM summary",
            "dimension_labels": [
                {
                    "dimension_id": "method",
                    "label": "large_language_models",
                    "confidence": 0.91,
                    "evidence": [{"source": "abstract", "quote": "This quote is not present in the paper."}],
                }
            ],
        }
    )
    profile, _record = build_paper_profile_with_llm(paper, dimensions=load_dimensions(), client=client)
    by_dimension = {row.dimension_id: row for row in profile.dimension_labels}
    assert by_dimension["method"].label == "unknown"
    assert by_dimension["method"].evidence == []


def test_cli_llm_mode_requires_credentials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RESEARCHKG_LLM_API_KEY", raising=False)
    profiles_path = tmp_path / "profiles.jsonl"
    with pytest.raises(RuntimeError, match="Missing LLM API key"):
        main(
            [
                "profile-papers",
                "--papers",
                str(Path(__file__).parent / "fixtures" / "papers.jsonl"),
                "--output",
                str(profiles_path),
                "--profile-mode",
                "llm",
                "--llm-model",
                "test-model",
                "--llm-api-key-env",
                "RESEARCHKG_LLM_API_KEY",
            ]
        )


class FakeLLMClient:
    def __init__(self, output: dict[str, object]) -> None:
        self.output = output

    def complete_json(self, *, task: str, prompt: str) -> LLMResult:
        return LLMResult(
            task=task,
            model="fake",
            prompt=prompt,
            output=self.output,
            raw_text=json.dumps(self.output),
        )
