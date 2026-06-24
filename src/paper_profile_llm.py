from __future__ import annotations

import json
from typing import Any

from contracts import validate_profile
from fileio import as_str_list, normalize_space
from llm_client import JSONLLMClient, LLMResult
from models import DimensionLabel, Evidence, Paper, PaperProfile
from provenance_schema import DimensionSpec


def build_paper_profile_with_llm(
    paper: Paper,
    *,
    dimensions: list[DimensionSpec],
    client: JSONLLMClient,
) -> tuple[PaperProfile, LLMResult]:
    prompt = render_paper_profile_prompt(paper, dimensions)
    result = client.complete_json(task="paper_profile_extraction", prompt=prompt)
    profile = paper_profile_from_llm_output(paper, result.output, dimensions=dimensions)
    validate_profile(profile)
    return profile, result


def render_paper_profile_prompt(paper: Paper, dimensions: list[DimensionSpec]) -> str:
    payload = {
        "paper": paper.to_record(),
        "dimensions": [dimension.to_record() for dimension in dimensions],
        "rules": [
            "Use dimensions as independent axes, not hierarchy levels.",
            "Choose only labels listed in the dimension schema, or use unknown when unsupported.",
            "Every non-unknown label must include at least one direct quote from the paper text.",
            "Do not use outside knowledge.",
            "Return rejected_alternatives when a plausible candidate was not selected.",
        ],
        "output_schema": {
            "summary": "string",
            "contributions": ["string"],
            "dimension_labels": [
                {
                    "dimension_id": "string",
                    "label": "string",
                    "confidence": 0.0,
                    "evidence": [{"source": "string", "quote": "string", "rationale": "string"}],
                    "rejected_alternatives": [{"label": "string", "reason": "string"}],
                }
            ],
            "entities": [{"name": "string", "entity_type": "string", "evidence_quote": "string"}],
        },
    }
    return "Build a scholarly provenance profile for this paper.\n\n" + json.dumps(payload, ensure_ascii=False, indent=2)


def paper_profile_from_llm_output(
    paper: Paper,
    output: dict[str, Any],
    *,
    dimensions: list[DimensionSpec],
) -> PaperProfile:
    allowed_by_dimension = {
        dimension.dimension_id: {label.label for label in dimension.labels} | {"unknown"}
        for dimension in dimensions
    }
    labels_by_dimension: dict[str, DimensionLabel] = {}
    for row in output.get("dimension_labels", []):
        if not isinstance(row, dict):
            continue
        dimension_id = normalize_space(row.get("dimension_id"))
        if dimension_id not in allowed_by_dimension:
            continue
        label = normalize_space(row.get("label")) or "unknown"
        if label not in allowed_by_dimension[dimension_id]:
            label = "unknown"
        evidence = [
            evidence
            for evidence_row in row.get("evidence", [])
            if isinstance(evidence_row, dict)
            for evidence in [_evidence_from_row(evidence_row, paper)]
            if evidence is not None
        ]
        if label != "unknown" and not evidence:
            label = "unknown"
        labels_by_dimension[dimension_id] = DimensionLabel(
            dimension_id=dimension_id,
            label=label,
            confidence=_confidence(row.get("confidence")),
            evidence=evidence if label != "unknown" else [],
            rejected_alternatives=[
                alt for alt in row.get("rejected_alternatives", []) if isinstance(alt, dict)
            ],
        )
    for dimension_id in allowed_by_dimension:
        labels_by_dimension.setdefault(
            dimension_id,
            DimensionLabel(dimension_id=dimension_id, label="unknown", confidence=0.0),
        )
    return PaperProfile(
        paper_id=paper.paper_id,
        title=paper.title,
        year=paper.year,
        summary=normalize_space(output.get("summary")) or (paper.abstract or paper.title)[:700],
        contributions=as_str_list(output.get("contributions")),
        dimension_labels=[labels_by_dimension[dimension.dimension_id] for dimension in dimensions],
        entities=[row for row in output.get("entities", []) if isinstance(row, dict)],
        metadata={
            "authors": paper.authors,
            "institutions": paper.institutions,
            "venue": paper.venue,
            "keywords": paper.keywords,
            "reference_count": len(paper.references),
            "profile_builder": "llm",
        },
    )


def _evidence_from_row(row: dict[str, Any], paper: Paper) -> Evidence | None:
    quote = normalize_space(row.get("quote"))
    source = normalize_space(row.get("source")) or "paper_text"
    rationale = normalize_space(row.get("rationale"))
    if not quote or quote.lower() not in paper.analysis_text.lower():
        return None
    return Evidence(source=source, quote=quote, rationale=rationale)


def _confidence(value: Any) -> float:
    try:
        score = float(value)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(1.0, score))
