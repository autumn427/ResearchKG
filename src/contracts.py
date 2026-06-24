from __future__ import annotations

from typing import Any

from fileio import normalize_space
from models import Paper, PaperProfile
from schema_versions import PAPER_INPUT_SCHEMA_VERSION, PAPER_PROFILE_SCHEMA_VERSION


REQUIRED_PAPER_FIELDS = ["paper_id", "title"]
OPTIONAL_PAPER_FIELDS = [
    "abstract",
    "full_text",
    "keywords",
    "references",
    "authors",
    "institutions",
    "venue",
    "year",
]


def validate_paper_input_record(row: dict[str, Any], *, source: str = "paper input") -> None:
    if not isinstance(row, dict):
        raise ValueError(f"{source}: expected object row")
    paper_id = normalize_space(row.get("paper_id") or row.get("doc_id") or row.get("id") or row.get("doi"))
    title = normalize_space(row.get("title"))
    abstract = normalize_space(row.get("abstract") or row.get("summary") or row.get("text"))
    full_text = normalize_space(row.get("full_text") or row.get("body_text"))
    if not paper_id:
        raise ValueError(f"{source}: missing required paper_id/doc_id/id/doi")
    if not title:
        raise ValueError(f"{source}: missing required title")
    if not abstract and not full_text:
        raise ValueError(f"{source}: paper requires abstract, summary, text, full_text, or body_text")


def validate_paper(paper: Paper, *, source: str = "paper") -> None:
    if not normalize_space(paper.paper_id):
        raise ValueError(f"{source}: missing paper_id")
    if not normalize_space(paper.title):
        raise ValueError(f"{source}: missing title")
    if not normalize_space(paper.abstract) and not normalize_space(paper.full_text):
        raise ValueError(f"{source}: paper requires abstract or full_text")


def validate_profile_record(row: dict[str, Any], *, source: str = "paper profile") -> None:
    if row.get("schema_version") != PAPER_PROFILE_SCHEMA_VERSION:
        raise ValueError(f"{source}: expected schema_version={PAPER_PROFILE_SCHEMA_VERSION}")
    if not normalize_space(row.get("paper_id")):
        raise ValueError(f"{source}: missing paper_id")
    labels = row.get("dimension_labels")
    if not isinstance(labels, list):
        raise ValueError(f"{source}: dimension_labels must be a list")
    for index, label in enumerate(labels):
        if not isinstance(label, dict):
            raise ValueError(f"{source}: dimension_labels[{index}] must be an object")
        if not normalize_space(label.get("dimension_id")):
            raise ValueError(f"{source}: dimension_labels[{index}] missing dimension_id")
        if not normalize_space(label.get("label")):
            raise ValueError(f"{source}: dimension_labels[{index}] missing label")


def validate_profile(profile: PaperProfile, *, source: str = "paper profile") -> None:
    validate_profile_record(profile.to_record(), source=source)


def paper_contract_summary() -> dict[str, Any]:
    return {
        "schema_version": PAPER_INPUT_SCHEMA_VERSION,
        "required_fields": list(REQUIRED_PAPER_FIELDS),
        "optional_fields": list(OPTIONAL_PAPER_FIELDS),
        "accepted_id_aliases": ["paper_id", "doc_id", "id", "doi"],
        "accepted_text_aliases": ["abstract", "summary", "text", "full_text", "body_text"],
        "openalex_policy": "authors, institutions, references, and citation identifiers are optional and must not block profiling.",
    }

