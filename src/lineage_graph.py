from __future__ import annotations

from pathlib import Path
from typing import Any

from fileio import as_str_list, iter_jsonl, normalize_space, read_json_or_jsonl, write_json, write_jsonl
from models import Evidence, LineageEdge, LineageNode, PaperProfile
from schema_versions import LINEAGE_GRAPH_SCHEMA_VERSION, PAPER_PROFILE_SCHEMA_VERSION


DIMENSION_RELATION_TYPES = {
    "research_field": "belongs_to_field",
    "method": "uses_method",
    "research_school": "belongs_to_school",
    "industry": "applies_to_industry",
    "academic_lineage": "inherits_from",
    "innovation_type": "introduces_innovation",
}

PAPER_RELATION_TYPES = {
    "cites",
    "extends",
    "uses_method",
    "compares_with",
    "inherits_from",
    "belongs_to_field",
    "belongs_to_school",
    "applies_to_industry",
    "introduces_innovation",
}


def graph_from_profiles(profiles: list[PaperProfile]) -> tuple[list[LineageNode], list[LineageEdge]]:
    nodes: dict[str, LineageNode] = {}
    edges: dict[str, LineageEdge] = {}
    for profile in profiles:
        paper_node_id = paper_node_id_for(profile.paper_id)
        nodes[paper_node_id] = LineageNode(
            node_id=paper_node_id,
            node_type="paper",
            label=profile.title,
            paper_id=profile.paper_id,
            metadata={"year": profile.year, "summary": profile.summary},
        )
        for label in profile.dimension_labels:
            if label.label == "unknown":
                continue
            dimension_node_id = dimension_node_id_for(label.dimension_id, label.label)
            nodes.setdefault(
                dimension_node_id,
                LineageNode(
                    node_id=dimension_node_id,
                    node_type="dimension_label",
                    label=label.label,
                    dimension_id=label.dimension_id,
                ),
            )
            relation_type = DIMENSION_RELATION_TYPES.get(label.dimension_id, "has_dimension_label")
            edge_id = f"{relation_type}:{paper_node_id}:{dimension_node_id}"
            edges[edge_id] = LineageEdge(
                edge_id=edge_id,
                source_id=paper_node_id,
                target_id=dimension_node_id,
                relation_type=relation_type,
                confidence=label.confidence,
                evidence=label.evidence,
            )
    return list(nodes.values()), list(edges.values())


def load_graph(root: str | Path) -> tuple[list[LineageNode], list[LineageEdge]]:
    root = Path(root)
    nodes_path = root / "graph" / "nodes.jsonl"
    edges_path = root / "graph" / "edges.jsonl"
    nodes = [_node_from_row(row) for row in iter_jsonl(nodes_path)] if nodes_path.exists() else []
    edges = [_edge_from_row(row) for row in iter_jsonl(edges_path)] if edges_path.exists() else []
    return nodes, edges


def write_graph(root: str | Path, nodes: list[LineageNode], edges: list[LineageEdge]) -> dict[str, Any]:
    root = Path(root)
    node_count = write_jsonl(root / "graph" / "nodes.jsonl", (row.to_record() for row in nodes))
    edge_count = write_jsonl(root / "graph" / "edges.jsonl", (row.to_record() for row in edges))
    summary = {"schema_version": LINEAGE_GRAPH_SCHEMA_VERSION, "nodes": node_count, "edges": edge_count}
    write_json(root / "graph" / "summary.json", summary)
    return summary


def merge_graph(
    existing_nodes: list[LineageNode],
    existing_edges: list[LineageEdge],
    new_nodes: list[LineageNode],
    new_edges: list[LineageEdge],
) -> tuple[list[LineageNode], list[LineageEdge]]:
    nodes = {row.node_id: row for row in existing_nodes}
    edges = {row.edge_id: row for row in existing_edges}
    for row in new_nodes:
        nodes[row.node_id] = row
    for row in new_edges:
        edges[row.edge_id] = row
    return list(nodes.values()), list(edges.values())


def load_profiles(path: str | Path) -> list[PaperProfile]:
    rows = read_json_or_jsonl(path)
    if isinstance(rows, dict):
        rows = [rows]
    return [_profile_from_row(row) for row in rows if isinstance(row, dict)]


def paper_node_id_for(paper_id: str) -> str:
    return f"paper:{normalize_space(paper_id)}"


def dimension_node_id_for(dimension_id: str, label: str) -> str:
    return f"{normalize_space(dimension_id)}:{normalize_space(label)}"


def _profile_from_row(row: dict[str, Any]) -> PaperProfile:
    from models import DimensionLabel, PaperProfile

    if row.get("schema_version") != PAPER_PROFILE_SCHEMA_VERSION:
        raise ValueError(f"Paper profile row missing schema_version={PAPER_PROFILE_SCHEMA_VERSION}")
    labels = []
    for label_row in row.get("dimension_labels", []):
        labels.append(
            DimensionLabel(
                dimension_id=str(label_row.get("dimension_id") or ""),
                label=str(label_row.get("label") or ""),
                confidence=float(label_row.get("confidence") or 0.0),
                evidence=[
                    Evidence(
                        source=str(evidence_row.get("source") or ""),
                        quote=str(evidence_row.get("quote") or ""),
                        rationale=str(evidence_row.get("rationale") or ""),
                    )
                    for evidence_row in label_row.get("evidence", [])
                    if isinstance(evidence_row, dict)
                ],
                linked_node_ids=as_str_list(label_row.get("linked_node_ids")),
                rejected_alternatives=list(label_row.get("rejected_alternatives") or []),
            )
        )
    year_raw = row.get("year")
    try:
        year = int(year_raw) if year_raw not in (None, "") else None
    except (TypeError, ValueError):
        year = None
    return PaperProfile(
        paper_id=str(row.get("paper_id") or ""),
        title=str(row.get("title") or ""),
        year=year,
        summary=str(row.get("summary") or ""),
        contributions=as_str_list(row.get("contributions")),
        dimension_labels=labels,
        entities=list(row.get("entities") or []),
        metadata=dict(row.get("metadata") or {}),
    )


def _node_from_row(row: dict[str, Any]) -> LineageNode:
    return LineageNode(
        node_id=str(row.get("node_id") or ""),
        node_type=str(row.get("node_type") or ""),
        label=str(row.get("label") or ""),
        dimension_id=str(row.get("dimension_id") or ""),
        description=str(row.get("description") or ""),
        paper_id=str(row.get("paper_id") or ""),
        metadata=dict(row.get("metadata") or {}),
    )


def _edge_from_row(row: dict[str, Any]) -> LineageEdge:
    return LineageEdge(
        edge_id=str(row.get("edge_id") or ""),
        source_id=str(row.get("source_id") or ""),
        target_id=str(row.get("target_id") or ""),
        relation_type=str(row.get("relation_type") or ""),
        confidence=float(row.get("confidence") or 0.0),
        evidence=[
            Evidence(
                source=str(evidence_row.get("source") or ""),
                quote=str(evidence_row.get("quote") or ""),
                rationale=str(evidence_row.get("rationale") or ""),
            )
            for evidence_row in row.get("evidence", [])
            if isinstance(evidence_row, dict)
        ],
        metadata=dict(row.get("metadata") or {}),
    )
