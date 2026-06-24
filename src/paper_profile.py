from __future__ import annotations

from pathlib import Path
from typing import Any

from contracts import validate_paper, validate_paper_input_record
from fileio import as_str_list, normalize_space, read_json_or_jsonl
from models import DimensionLabel, Evidence, Paper, PaperProfile
from provenance_schema import DimensionSpec, load_dimensions


def load_papers(path: str | Path) -> list[Paper]:
    value = read_json_or_jsonl(path)
    rows = value if isinstance(value, list) else [value]
    papers = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"{path}: row {index} must be an object")
        validate_paper_input_record(row, source=f"{path}: row {index}")
        paper = paper_from_record(row)
        validate_paper(paper, source=f"{path}: row {index}")
        papers.append(paper)
    return papers


def paper_from_record(row: dict[str, Any]) -> Paper:
    paper_id = normalize_space(
        row.get("paper_id")
        or row.get("doc_id")
        or row.get("id")
        or row.get("doi")
        or row.get("title")
        or "paper"
    )
    year_raw = row.get("year") or row.get("publication_year")
    try:
        year = int(year_raw) if year_raw not in (None, "") else None
    except (TypeError, ValueError):
        year = None
    return Paper(
        paper_id=paper_id,
        title=normalize_space(row.get("title")),
        abstract=normalize_space(row.get("abstract") or row.get("summary") or row.get("text")),
        year=year,
        authors=as_str_list(row.get("authors")),
        institutions=as_str_list(row.get("institutions")),
        venue=normalize_space(row.get("venue") or row.get("source")),
        keywords=as_str_list(row.get("keywords")),
        references=as_str_list(row.get("references") or row.get("referenced_works")),
        full_text=normalize_space(row.get("full_text") or row.get("body_text")),
        raw=dict(row),
    )


def build_paper_profile(
    paper: Paper,
    *,
    dimensions: list[DimensionSpec] | None = None,
) -> PaperProfile:
    dimensions = dimensions or load_dimensions()
    text = _profile_text(paper)
    labels = [_label_dimension(paper, dimension, text) for dimension in dimensions]
    profile = PaperProfile(
        paper_id=paper.paper_id,
        title=paper.title,
        year=paper.year,
        summary=_summary_from_paper(paper),
        contributions=_contribution_phrases(paper),
        dimension_labels=[label for label in labels if label is not None],
        entities=_entity_hints(paper, dimensions),
        metadata={
            "authors": paper.authors,
            "institutions": paper.institutions,
            "venue": paper.venue,
            "keywords": paper.keywords,
            "reference_count": len(paper.references),
            "profile_builder": "deterministic_keyword_bootstrap",
        },
    )
    return profile


def _label_dimension(paper: Paper, dimension: DimensionSpec, text: str) -> DimensionLabel | None:
    best_label = ""
    best_score = 0
    best_alias = ""
    lowered = text.lower()
    for spec in dimension.labels:
        terms = [spec.label.replace("_", " "), *spec.aliases, spec.definition]
        score = 0
        hit = ""
        for term in terms:
            term_norm = normalize_space(term).lower()
            if term_norm and term_norm in lowered:
                score += max(1, min(4, len(term_norm.split())))
                hit = hit or term
        if score > best_score:
            best_label = spec.label
            best_score = score
            best_alias = hit
    if not best_label:
        return DimensionLabel(
            dimension_id=dimension.dimension_id,
            label="unknown",
            confidence=0.0,
            evidence=[],
            rejected_alternatives=[],
        )
    quote = _quote_for_hit(paper, best_alias)
    return DimensionLabel(
        dimension_id=dimension.dimension_id,
        label=best_label,
        confidence=min(0.95, 0.35 + best_score * 0.12),
        evidence=[Evidence(source="paper_text", quote=quote, rationale=f"Matched schema cue: {best_alias}")],
    )


def _profile_text(paper: Paper) -> str:
    return " ".join(
        part
        for part in [
            paper.title,
            paper.abstract,
            " ".join(paper.keywords),
            paper.venue,
            paper.full_text,
            " ".join(paper.references),
        ]
        if part
    )


def _quote_for_hit(paper: Paper, hit: str) -> str:
    for field in [paper.title, paper.abstract, paper.full_text, " ".join(paper.keywords), " ".join(paper.references)]:
        if hit and hit.lower() in field.lower():
            return field[:500]
    return (paper.abstract or paper.title)[:500]


def _summary_from_paper(paper: Paper) -> str:
    return (paper.abstract or paper.title)[:700]


def _contribution_phrases(paper: Paper) -> list[str]:
    text = paper.abstract or paper.full_text or paper.title
    cues = ["introduce", "propose", "present", "develop", "show", "demonstrate", "contribute"]
    sentences = [part.strip() for part in text.replace(";", ".").split(".") if part.strip()]
    selected = [sentence for sentence in sentences if any(cue in sentence.lower() for cue in cues)]
    return selected[:5] or sentences[:2]


def _entity_hints(paper: Paper, dimensions: list[DimensionSpec]) -> list[dict[str, Any]]:
    hints: list[dict[str, Any]] = []
    text = _profile_text(paper).lower()
    for dimension in dimensions:
        for spec in dimension.labels:
            if spec.label.replace("_", " ") in text or any(alias.lower() in text for alias in spec.aliases):
                hints.append(
                    {
                        "name": spec.label.replace("_", " "),
                        "entity_type": dimension.dimension_id,
                        "source": "dimension_schema_match",
                    }
                )
    return hints[:24]
