from __future__ import annotations

from pathlib import Path
from typing import Any

from lineage_graph import graph_from_profiles, write_graph
from llm_client import JSONLLMClient
from paper_profile import build_paper_profile, load_papers
from paper_profile_llm import build_paper_profile_with_llm
from provenance_schema import load_dimensions


def build_researchkg(
    papers_path: str | Path,
    *,
    output_root: str | Path,
    dimensions_path: str | Path | None = None,
    llm_client: JSONLLMClient | None = None,
) -> dict[str, Any]:
    dimensions = load_dimensions(dimensions_path)
    profiles = []
    for paper in load_papers(papers_path):
        if llm_client is None:
            profiles.append(build_paper_profile(paper, dimensions=dimensions))
        else:
            profile, _record = build_paper_profile_with_llm(paper, dimensions=dimensions, client=llm_client)
            profiles.append(profile)
    nodes, edges = graph_from_profiles(profiles)
    summary = write_graph(output_root, nodes, edges)
    return {"papers": len(profiles), **summary, "output_root": str(output_root)}
