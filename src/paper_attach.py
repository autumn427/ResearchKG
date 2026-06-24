from __future__ import annotations

from pathlib import Path
from typing import Any

from fileio import write_json, write_jsonl
from lineage_graph import graph_from_profiles, load_graph, merge_graph, write_graph
from llm_client import JSONLLMClient
from models import Paper, PaperProfile, attach_report_schema_version
from paper_profile import build_paper_profile, load_papers
from paper_profile_llm import build_paper_profile_with_llm
from paper_attach_llm import adjudicate_attach_edges
from paper_retrieval import retrieve_attach_candidates
from provenance_schema import load_dimensions


def attach_paper(
    paper: Paper,
    *,
    graph_root: str | Path,
    dimensions_path: str | Path | None = None,
    profile_mode: str = "deterministic",
    attach_mode: str = "deterministic",
    profile_client: JSONLLMClient | None = None,
    attach_client: JSONLLMClient | None = None,
    candidate_limit: int = 24,
) -> dict[str, Any]:
    dimensions = load_dimensions(dimensions_path)
    profile, profile_llm_record = _build_profile(
        paper,
        dimensions=dimensions,
        profile_mode=profile_mode,
        profile_client=profile_client,
    )
    existing_nodes, existing_edges = load_graph(graph_root)
    candidates = retrieve_attach_candidates(profile, existing_nodes, existing_edges, limit=candidate_limit)
    base_nodes, base_edges = graph_from_profiles([profile])
    llm_edges = []
    review_queue = []
    attach_llm_record = None
    if attach_mode == "llm":
        if attach_client is None:
            raise RuntimeError("attach_mode=llm requires an attach_client.")
        llm_edges, review_queue, attach_llm_record = adjudicate_attach_edges(
            profile,
            candidates,
            client=attach_client,
        )
    elif attach_mode != "deterministic":
        raise ValueError(f"Unsupported attach_mode: {attach_mode}")
    new_edges = [*base_edges, *llm_edges]
    merged_nodes, merged_edges = merge_graph(existing_nodes, existing_edges, base_nodes, new_edges)
    write_graph(graph_root, merged_nodes, merged_edges)
    output_root = Path(graph_root) / "attached" / profile.paper_id
    llm_records = [
        row.to_record()
        for row in [profile_llm_record, attach_llm_record]
        if row is not None
    ]
    report = {
        "schema_version": attach_report_schema_version(),
        "paper_id": profile.paper_id,
        "title": profile.title,
        "profile_mode": profile_mode,
        "attach_mode": attach_mode,
        "profile": profile.to_record(),
        "candidate_nodes": candidates,
        "attached_node_ids": [edge.target_id for edge in new_edges],
        "attached_edge_ids": [edge.edge_id for edge in new_edges],
        "base_edge_ids": [edge.edge_id for edge in base_edges],
        "llm_attach_edge_ids": [edge.edge_id for edge in llm_edges],
        "review_queue": review_queue,
        "candidate_records_path": str(output_root / "attached_paper_candidates.jsonl"),
        "llm_records_path": str(output_root / "attached_paper_llm_records.jsonl") if llm_records else "",
        "graph_root": str(graph_root),
    }
    write_json(output_root / "attached_paper_profile.json", profile.to_record())
    write_jsonl(output_root / "attached_paper_candidates.jsonl", candidates)
    write_jsonl(output_root / "attached_paper_edges.jsonl", (edge.to_record() for edge in new_edges))
    if llm_records:
        write_jsonl(output_root / "attached_paper_llm_records.jsonl", llm_records)
    write_json(output_root / "attached_paper_report.json", report)
    (output_root / "attached_paper_report.html").write_text(render_attach_report(report), encoding="utf-8")
    return report


def attach_papers(
    paper_path: str | Path,
    *,
    graph_root: str | Path,
    dimensions_path: str | Path | None = None,
    profile_mode: str = "deterministic",
    attach_mode: str = "deterministic",
    profile_client: JSONLLMClient | None = None,
    attach_client: JSONLLMClient | None = None,
    candidate_limit: int = 24,
) -> list[dict[str, Any]]:
    return [
        attach_paper(
            paper,
            graph_root=graph_root,
            dimensions_path=dimensions_path,
            profile_mode=profile_mode,
            attach_mode=attach_mode,
            profile_client=profile_client,
            attach_client=attach_client,
            candidate_limit=candidate_limit,
        )
        for paper in load_papers(paper_path)
    ]


def _build_profile(
    paper: Paper,
    *,
    dimensions: Any,
    profile_mode: str,
    profile_client: JSONLLMClient | None,
) -> tuple[PaperProfile, Any]:
    if profile_mode == "deterministic":
        return build_paper_profile(paper, dimensions=dimensions), None
    if profile_mode == "llm":
        if profile_client is None:
            raise RuntimeError("profile_mode=llm requires a profile_client.")
        return build_paper_profile_with_llm(paper, dimensions=dimensions, client=profile_client)
    raise ValueError(f"Unsupported profile_mode: {profile_mode}")


def render_attach_report(report: dict[str, Any]) -> str:
    profile = report["profile"]
    label_rows = []
    for label in profile.get("dimension_labels", []):
        evidence = "; ".join(row.get("quote", "") for row in label.get("evidence", []) if row.get("quote"))
        label_rows.append(
            "<tr>"
            f"<td>{_esc(label.get('dimension_id'))}</td>"
            f"<td>{_esc(label.get('label'))}</td>"
            f"<td>{float(label.get('confidence') or 0):.2f}</td>"
            f"<td>{_esc(evidence)}</td>"
            "</tr>"
        )
    candidate_items = "".join(
        "<li>"
        f"{_esc(row.get('node_type'))} "
        f"{_esc(row.get('dimension_id'))}: {_esc(row.get('label'))} "
        f"<code>{_esc(row.get('node_id'))}</code> "
        f"score={float(row.get('score') or 0):.2f}"
        "</li>"
        for row in report.get("candidate_nodes", [])
    )
    attach_items = "".join(
        f"<li><code>{_esc(edge_id)}</code></li>"
        for edge_id in report.get("llm_attach_edge_ids", [])
    )
    review_items = "".join(
        f"<li>{_esc(row.get('target_id'))}: {_esc(row.get('reason') or row.get('reasons'))}</li>"
        for row in report.get("review_queue", [])
    )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>ResearchKG Attach Report</title>
  <style>
    body {{ font-family: Arial, sans-serif; margin: 32px; color: #1f2937; }}
    table {{ border-collapse: collapse; width: 100%; }}
    th, td {{ border: 1px solid #d1d5db; padding: 8px; vertical-align: top; }}
    th {{ background: #f3f4f6; text-align: left; }}
    code {{ background: #f3f4f6; padding: 1px 4px; }}
  </style>
</head>
<body>
  <h1>{_esc(profile.get("title"))}</h1>
  <p><strong>Paper:</strong> <code>{_esc(profile.get("paper_id"))}</code></p>
  <p>
    <strong>Profile mode:</strong> {_esc(report.get("profile_mode"))} |
    <strong>Attach mode:</strong> {_esc(report.get("attach_mode"))}
  </p>
  <p>{_esc(profile.get("summary"))}</p>
  <h2>Dimension Labels</h2>
  <table>
    <thead><tr><th>Dimension</th><th>Label</th><th>Confidence</th><th>Evidence</th></tr></thead>
    <tbody>{''.join(label_rows)}</tbody>
  </table>
  <h2>Matched Existing Nodes</h2>
  <ul>{candidate_items or '<li>No existing node matched before attach.</li>'}</ul>
  <h2>LLM Attach Edges</h2>
  <ul>{attach_items or '<li>No LLM attach edges accepted.</li>'}</ul>
  <h2>Review Queue</h2>
  <ul>{review_items or '<li>No review items.</li>'}</ul>
</body>
</html>
"""


def _esc(value: Any) -> str:
    return (
        str(value or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
