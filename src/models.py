from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from schema_versions import (
    ATTACH_REPORT_SCHEMA_VERSION,
    LINEAGE_EDGE_SCHEMA_VERSION,
    LINEAGE_NODE_SCHEMA_VERSION,
    PAPER_INPUT_SCHEMA_VERSION,
    PAPER_PROFILE_SCHEMA_VERSION,
)


@dataclass
class Paper:
    paper_id: str
    title: str
    abstract: str = ""
    year: int | None = None
    authors: list[str] = field(default_factory=list)
    institutions: list[str] = field(default_factory=list)
    venue: str = ""
    keywords: list[str] = field(default_factory=list)
    references: list[str] = field(default_factory=list)
    full_text: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def analysis_text(self) -> str:
        parts = [self.title, self.abstract, self.full_text]
        return "\n".join(part.strip() for part in parts if part and part.strip())

    def to_record(self) -> dict[str, Any]:
        return {"schema_version": PAPER_INPUT_SCHEMA_VERSION, **asdict(self)}


@dataclass
class Evidence:
    source: str
    quote: str
    rationale: str = ""

    def to_record(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DimensionLabel:
    dimension_id: str
    label: str
    confidence: float
    evidence: list[Evidence] = field(default_factory=list)
    linked_node_ids: list[str] = field(default_factory=list)
    rejected_alternatives: list[dict[str, Any]] = field(default_factory=list)

    def to_record(self) -> dict[str, Any]:
        return {
            "dimension_id": self.dimension_id,
            "label": self.label,
            "confidence": self.confidence,
            "evidence": [row.to_record() for row in self.evidence],
            "linked_node_ids": self.linked_node_ids,
            "rejected_alternatives": self.rejected_alternatives,
        }


@dataclass
class PaperProfile:
    paper_id: str
    title: str
    year: int | None = None
    summary: str = ""
    contributions: list[str] = field(default_factory=list)
    dimension_labels: list[DimensionLabel] = field(default_factory=list)
    entities: list[dict[str, Any]] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": PAPER_PROFILE_SCHEMA_VERSION,
            "paper_id": self.paper_id,
            "title": self.title,
            "year": self.year,
            "summary": self.summary,
            "contributions": self.contributions,
            "dimension_labels": [row.to_record() for row in self.dimension_labels],
            "entities": self.entities,
            "metadata": self.metadata,
        }


@dataclass
class LineageNode:
    node_id: str
    node_type: str
    label: str
    dimension_id: str = ""
    description: str = ""
    paper_id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_record(self) -> dict[str, Any]:
        return {"schema_version": LINEAGE_NODE_SCHEMA_VERSION, **asdict(self)}


@dataclass
class LineageEdge:
    edge_id: str
    source_id: str
    target_id: str
    relation_type: str
    confidence: float = 0.0
    evidence: list[Evidence] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_record(self) -> dict[str, Any]:
        return {
            "schema_version": LINEAGE_EDGE_SCHEMA_VERSION,
            "edge_id": self.edge_id,
            "source_id": self.source_id,
            "target_id": self.target_id,
            "relation_type": self.relation_type,
            "confidence": self.confidence,
            "evidence": [row.to_record() for row in self.evidence],
            "metadata": self.metadata,
        }


def attach_report_schema_version() -> str:
    return ATTACH_REPORT_SCHEMA_VERSION
