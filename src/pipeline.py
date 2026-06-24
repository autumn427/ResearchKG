from __future__ import annotations

from pathlib import Path
from typing import Any

from lineage_graph import graph_from_profiles, write_graph
from paper_profile import build_paper_profile, load_papers
from provenance_schema import load_dimensions


def build_researchkg(
    papers_path: str | Path,
    *,
    output_root: str | Path,
    dimensions_path: str | Path | None = None,
) -> dict[str, Any]:
    dimensions = load_dimensions(dimensions_path)
    profiles = [build_paper_profile(paper, dimensions=dimensions) for paper in load_papers(papers_path)]
    nodes, edges = graph_from_profiles(profiles)
    summary = write_graph(output_root, nodes, edges)
    return {"papers": len(profiles), **summary, "output_root": str(output_root)}

