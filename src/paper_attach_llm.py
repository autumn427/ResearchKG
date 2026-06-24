from __future__ import annotations

import json
from typing import Any

from fileio import normalize_space
from lineage_graph import PAPER_RELATION_TYPES, paper_node_id_for
from llm_client import JSONLLMClient, LLMResult
from models import Evidence, LineageEdge, PaperProfile


def adjudicate_attach_edges(
    profile: PaperProfile,
    candidates: list[dict[str, Any]],
    *,
    client: JSONLLMClient,
) -> tuple[list[LineageEdge], list[dict[str, Any]], LLMResult]:
    prompt = render_attach_prompt(profile, candidates)
    result = client.complete_json(task="paper_attach_adjudication", prompt=prompt)
    edges, review_queue = attach_edges_from_llm_output(profile, result.output, candidates=candidates)
    return edges, review_queue, result


def render_attach_prompt(profile: PaperProfile, candidates: list[dict[str, Any]]) -> str:
    payload = {
        "paper_profile": profile.to_record(),
        "candidate_nodes": candidates,
        "relation_types": sorted(PAPER_RELATION_TYPES),
        "rules": [
            "Use only candidate node_id values as target_id.",
            "Use source_id as the paper node id, or leave it empty to mean the current paper.",
            "Every accepted edge must include at least one quote copied from a profile label evidence quote or title.",
            "Do not use outside knowledge, citation claims, or OpenAlex metadata unless present in the payload.",
            "Put uncertain or rejected candidate decisions in review_queue.",
        ],
        "output_schema": {
            "edges": [
                {
                    "source_id": "string",
                    "target_id": "string",
                    "relation_type": "string",
                    "confidence": 0.0,
                    "evidence": [{"source": "string", "quote": "string", "rationale": "string"}],
                    "why_not": ["string"],
                }
            ],
            "review_queue": [{"target_id": "string", "reason": "string"}],
        },
    }
    return "Attach the new paper to the existing ResearchKG lineage graph.\n\n" + json.dumps(
        payload,
        ensure_ascii=False,
        indent=2,
    )


def attach_edges_from_llm_output(
    profile: PaperProfile,
    output: dict[str, Any],
    *,
    candidates: list[dict[str, Any]],
) -> tuple[list[LineageEdge], list[dict[str, Any]]]:
    current_paper_node = paper_node_id_for(profile.paper_id)
    candidate_ids = {
        normalize_space(row.get("node_id")): normalize_space(row.get("node_id"))
        for row in candidates
        if isinstance(row, dict) and normalize_space(row.get("node_id"))
    }
    candidate_ids.update(
        {
            normalize_space(row.get("candidate_id")): normalize_space(row.get("node_id"))
            for row in candidates
            if (
                isinstance(row, dict)
                and normalize_space(row.get("candidate_id"))
                and normalize_space(row.get("node_id"))
            )
        }
    )
    evidence_text = _profile_evidence_text(profile)
    edges: list[LineageEdge] = []
    review_queue = [
        row for row in output.get("review_queue", []) if isinstance(row, dict)
    ]
    for index, row in enumerate(output.get("edges", [])):
        if not isinstance(row, dict):
            review_queue.append({"reason": "edge row is not an object", "row_index": index})
            continue
        source_id = normalize_space(row.get("source_id")) or current_paper_node
        target_key = normalize_space(row.get("target_id"))
        target_id = candidate_ids.get(target_key, "")
        relation_type = normalize_space(row.get("relation_type"))
        rejection_reasons = []
        if source_id != current_paper_node:
            rejection_reasons.append("invalid_source_id")
        if not target_id:
            rejection_reasons.append("invalid_target_id")
        if relation_type not in PAPER_RELATION_TYPES:
            rejection_reasons.append("invalid_relation_type")
        evidence = [
            evidence
            for evidence_row in row.get("evidence", [])
            if isinstance(evidence_row, dict)
            for evidence in [_evidence_from_row(evidence_row, evidence_text)]
            if evidence is not None
        ]
        if not evidence:
            rejection_reasons.append("missing_valid_profile_evidence")
        if rejection_reasons:
            review_queue.append(
                {
                    "target_id": target_key,
                    "relation_type": relation_type,
                    "reasons": rejection_reasons,
                    "edge": row,
                }
            )
            continue
        edge_id = f"llm_attach:{relation_type}:{current_paper_node}:{target_id}"
        edges.append(
            LineageEdge(
                edge_id=edge_id,
                source_id=current_paper_node,
                target_id=target_id,
                relation_type=relation_type,
                confidence=_confidence(row.get("confidence")),
                evidence=evidence,
                metadata={"attach_source": "llm", "why_not": row.get("why_not") or []},
            )
        )
    return edges, review_queue


def _evidence_from_row(row: dict[str, Any], evidence_text: str) -> Evidence | None:
    quote = normalize_space(row.get("quote"))
    if not quote or quote.lower() not in evidence_text.lower():
        return None
    return Evidence(
        source=normalize_space(row.get("source")) or "paper_profile",
        quote=quote,
        rationale=normalize_space(row.get("rationale")),
    )


def _profile_evidence_text(profile: PaperProfile) -> str:
    parts = [profile.title]
    for label in profile.dimension_labels:
        parts.extend(evidence.quote for evidence in label.evidence)
    return "\n".join(part for part in parts if part)


def _confidence(value: Any) -> float:
    try:
        score = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, score))
