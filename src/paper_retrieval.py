from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from fileio import normalize_space
from lineage_graph import paper_node_id_for
from models import LineageEdge, LineageNode, PaperProfile
from schema_versions import ATTACH_CANDIDATE_SCHEMA_VERSION


_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_STOPWORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "by",
    "for",
    "from",
    "in",
    "into",
    "is",
    "of",
    "on",
    "or",
    "paper",
    "that",
    "the",
    "this",
    "to",
    "we",
    "with",
}


def retrieve_attach_candidates(
    profile: PaperProfile,
    nodes: list[LineageNode],
    edges: list[LineageEdge],
    *,
    limit: int = 24,
) -> list[dict[str, Any]]:
    """Recall existing graph nodes that are plausible attach targets."""
    limit = max(0, int(limit))
    if limit == 0:
        return []

    node_by_id = {node.node_id: node for node in nodes}
    profile_labels = _profile_label_pairs(profile)
    profile_dimensions = {dimension_id for dimension_id, _label in profile_labels}
    profile_terms = _tokens_for_text(_profile_retrieval_text(profile))
    paper_labels = _paper_label_pairs(edges, node_by_id)
    skipped_paper_node_id = paper_node_id_for(profile.paper_id)

    candidates = []
    for node in nodes:
        if node.node_id == skipped_paper_node_id:
            continue
        score, reasons = _score_node(
            node,
            profile_labels=profile_labels,
            profile_dimensions=profile_dimensions,
            profile_terms=profile_terms,
            paper_labels=paper_labels.get(node.node_id, set()),
        )
        if score <= 0:
            continue
        candidates.append(_candidate_record(node, score=score, reasons=reasons))

    candidates.sort(key=lambda row: (-float(row["score"]), str(row["node_type"]), str(row["node_id"])))
    return candidates[:limit]


def _score_node(
    node: LineageNode,
    *,
    profile_labels: set[tuple[str, str]],
    profile_dimensions: set[str],
    profile_terms: set[str],
    paper_labels: set[tuple[str, str]],
) -> tuple[float, list[str]]:
    score = 0.0
    reasons: list[str] = []
    if node.node_type == "dimension_label":
        label_pair = (node.dimension_id, node.label)
        if label_pair in profile_labels:
            score += 6.0
            reasons.append(f"same_dimension_label:{node.dimension_id}={node.label}")
        elif node.dimension_id in profile_dimensions:
            score += 2.0
            reasons.append(f"same_dimension_axis:{node.dimension_id}")
    elif node.node_type == "paper":
        shared_labels = sorted(paper_labels & profile_labels)
        shared_dimensions = sorted({dimension_id for dimension_id, _label in paper_labels} & profile_dimensions)
        if shared_labels:
            score += 4.0 * len(shared_labels)
            reasons.extend(f"shares_dimension_label:{dimension_id}={label}" for dimension_id, label in shared_labels)
        if shared_dimensions:
            score += 0.25 * len(shared_dimensions)
            reasons.extend(f"shares_dimension_axis:{dimension_id}" for dimension_id in shared_dimensions)

    overlap = _jaccard(profile_terms, _tokens_for_text(_node_retrieval_text(node)))
    if overlap > 0:
        score += min(3.0, overlap * 6.0)
        reasons.append(f"profile_text_overlap:{overlap:.3f}")
    return score, reasons


def _candidate_record(node: LineageNode, *, score: float, reasons: list[str]) -> dict[str, Any]:
    metadata = dict(node.metadata or {})
    return {
        "schema_version": ATTACH_CANDIDATE_SCHEMA_VERSION,
        "candidate_id": node.node_id,
        "node_id": node.node_id,
        "node_type": node.node_type,
        "label": node.label,
        "dimension_id": node.dimension_id,
        "paper_id": node.paper_id,
        "score": round(score, 6),
        "reasons": reasons,
        "metadata": {
            key: value
            for key, value in metadata.items()
            if key in {"year", "summary", "venue", "keywords", "profile_builder"}
        },
    }


def _profile_label_pairs(profile: PaperProfile) -> set[tuple[str, str]]:
    return {
        (label.dimension_id, label.label)
        for label in profile.dimension_labels
        if label.dimension_id and label.label and label.label != "unknown"
    }


def _paper_label_pairs(
    edges: list[LineageEdge],
    node_by_id: dict[str, LineageNode],
) -> dict[str, set[tuple[str, str]]]:
    labels_by_paper: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for edge in edges:
        source = node_by_id.get(edge.source_id)
        target = node_by_id.get(edge.target_id)
        if source is None or target is None:
            continue
        if source.node_type == "paper" and target.node_type == "dimension_label":
            labels_by_paper[source.node_id].add((target.dimension_id, target.label))
        elif source.node_type == "dimension_label" and target.node_type == "paper":
            labels_by_paper[target.node_id].add((source.dimension_id, source.label))
    return labels_by_paper


def _profile_retrieval_text(profile: PaperProfile) -> str:
    parts = [profile.title, profile.summary, " ".join(profile.contributions)]
    for label in profile.dimension_labels:
        parts.extend([label.dimension_id, label.label.replace("_", " ")])
        parts.extend(evidence.quote for evidence in label.evidence)
    for entity in profile.entities:
        if isinstance(entity, dict):
            parts.extend(
                [
                    str(entity.get("name") or ""),
                    str(entity.get("entity_type") or ""),
                    str(entity.get("evidence_quote") or ""),
                ]
            )
    return " ".join(part for part in parts if part)


def _node_retrieval_text(node: LineageNode) -> str:
    return " ".join(
        part
        for part in [
            node.label,
            node.description,
            node.dimension_id,
            node.paper_id,
            _metadata_text(node.metadata),
        ]
        if part
    )


def _metadata_text(value: Any) -> str:
    if isinstance(value, dict):
        return " ".join(_metadata_text(item) for item in value.values())
    if isinstance(value, list | tuple | set):
        return " ".join(_metadata_text(item) for item in value)
    return normalize_space(value)


def _tokens_for_text(text: str) -> set[str]:
    tokens: set[str] = set()
    for match in _TOKEN_RE.finditer(text.lower().replace("_", " ")):
        token = match.group(0)
        if token and token not in _STOPWORDS and len(token) > 1:
            tokens.add(token)
    return tokens


def _jaccard(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)
