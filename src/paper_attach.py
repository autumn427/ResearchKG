from __future__ import annotations

from pathlib import Path
from typing import Any

from fileio import write_json, write_jsonl
from lineage_graph import graph_from_profiles, load_graph, merge_graph, write_graph
from models import LineageEdge, LineageNode, Paper, attach_report_schema_version
from paper_profile import build_paper_profile, load_papers
from provenance_schema import load_dimensions


def attach_paper(
    paper: Paper,
    *,
    graph_root: str | Path,
    dimensions_path: str | Path | None = None,
) -> dict[str, Any]:
    dimensions = load_dimensions(dimensions_path)
    profile = build_paper_profile(paper, dimensions=dimensions)
    new_nodes, new_edges = graph_from_profiles([profile])
    existing_nodes, existing_edges = load_graph(graph_root)
    candidates = candidate_nodes_for_profile(profile, existing_nodes)
    merged_nodes, merged_edges = merge_graph(existing_nodes, existing_edges, new_nodes, new_edges)
    write_graph(graph_root, merged_nodes, merged_edges)
    output_root = Path(graph_root) / "attached" / profile.paper_id
    report = {
        "schema_version": attach_report_schema_version(),
        "paper_id": profile.paper_id,
        "title": profile.title,
        "profile": profile.to_record(),
        "candidate_nodes": candidates,
        "attached_node_ids": [edge.target_id for edge in new_edges],
        "attached_edge_ids": [edge.edge_id for edge in new_edges],
        "graph_root": str(graph_root),
    }
    write_json(output_root / "attached_paper_profile.json", profile.to_record())
    write_jsonl(output_root / "attached_paper_edges.jsonl", (edge.to_record() for edge in new_edges))
    write_json(output_root / "attached_paper_report.json", report)
    (output_root / "attached_paper_report.html").write_text(render_attach_report(report), encoding="utf-8")
    return report


def attach_papers(
    paper_path: str | Path,
    *,
    graph_root: str | Path,
    dimensions_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    return [
        attach_paper(paper, graph_root=graph_root, dimensions_path=dimensions_path)
        for paper in load_papers(paper_path)
    ]


def candidate_nodes_for_profile(profile: Any, nodes: list[LineageNode]) -> list[dict[str, Any]]:
    label_pairs = {
        (label.dimension_id, label.label)
        for label in profile.dimension_labels
        if label.label and label.label != "unknown"
    }
    candidates = []
    for node in nodes:
        if node.node_type != "dimension_label":
            continue
        if (node.dimension_id, node.label) in label_pairs:
            candidates.append(
                {
                    "node_id": node.node_id,
                    "label": node.label,
                    "dimension_id": node.dimension_id,
                    "reason": "same_dimension_label",
                }
            )
    return candidates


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
        f"<li>{_esc(row.get('dimension_id'))}: {_esc(row.get('label'))} <code>{_esc(row.get('node_id'))}</code></li>"
        for row in report.get("candidate_nodes", [])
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
  <p>{_esc(profile.get("summary"))}</p>
  <h2>Dimension Labels</h2>
  <table>
    <thead><tr><th>Dimension</th><th>Label</th><th>Confidence</th><th>Evidence</th></tr></thead>
    <tbody>{''.join(label_rows)}</tbody>
  </table>
  <h2>Matched Existing Nodes</h2>
  <ul>{candidate_items or '<li>No existing node matched before attach.</li>'}</ul>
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
