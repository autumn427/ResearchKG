from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from fileio import as_str_list, read_json


@dataclass
class LabelSpec:
    label: str
    definition: str
    aliases: list[str] = field(default_factory=list)
    inclusion_criteria: list[str] = field(default_factory=list)
    exclusion_criteria: list[str] = field(default_factory=list)


@dataclass
class DimensionSpec:
    dimension_id: str
    display_name: str
    definition: str
    evidence_fields: list[str]
    labels: list[LabelSpec] = field(default_factory=list)

    def to_record(self) -> dict[str, Any]:
        return asdict(self)


DEFAULT_DIMENSIONS: list[DimensionSpec] = [
    DimensionSpec(
        dimension_id="research_field",
        display_name="Research Field",
        definition="The scholarly field or subfield that the paper primarily contributes to.",
        evidence_fields=["title", "abstract", "keywords", "venue"],
        labels=[
            LabelSpec("artificial_intelligence", "AI, machine learning, NLP, computer vision, robotics, or related computational intelligence work.", ["AI", "machine learning", "large language model", "deep learning"]),
            LabelSpec("computational_social_science", "Computational methods used to study social behavior, institutions, communication, policy, or society.", ["social media", "platform governance", "digital trace"]),
            LabelSpec("biomedicine", "Biomedical, clinical, molecular, public-health, or life-science research.", ["clinical", "genomic", "protein", "disease"]),
            LabelSpec("materials_science", "Materials discovery, characterization, synthesis, or property prediction.", ["material", "polymer", "catalyst", "alloy"]),
        ],
    ),
    DimensionSpec(
        dimension_id="method",
        display_name="Research Method",
        definition="The primary method, model, experimental design, or analytical approach used by the paper.",
        evidence_fields=["abstract", "methods", "keywords"],
        labels=[
            LabelSpec("large_language_models", "Use, analysis, adaptation, or evaluation of large language models.", ["large language model", "LLM", "GPT", "instruction tuning", "prompting"]),
            LabelSpec("graph_methods", "Graph, network, knowledge-graph, citation-graph, or relation-graph methods.", ["knowledge graph", "network", "graph neural network"]),
            LabelSpec("statistical_inference", "Statistical modeling, causal inference, estimation, hypothesis testing, or uncertainty quantification.", ["regression", "causal", "Bayesian"]),
            LabelSpec("experimental_evaluation", "Controlled experiments, benchmark evaluation, user studies, or comparative evaluation protocols.", ["benchmark", "experiment", "evaluation"]),
        ],
    ),
    DimensionSpec(
        dimension_id="research_school",
        display_name="Research School",
        definition="The intellectual tradition, paradigm, or research community the paper aligns with.",
        evidence_fields=["related_work", "abstract", "references"],
        labels=[
            LabelSpec("symbolic_knowledge_representation", "Knowledge representation, ontology, semantic web, rule-based reasoning, or structured symbolic modeling.", ["ontology", "semantic web", "RDF"]),
            LabelSpec("data_driven_prediction", "Predictive modeling and empirical pattern learning from data.", ["prediction", "supervised learning", "classification"]),
            LabelSpec("human_centered_computing", "Human-computer interaction, user studies, participatory design, or socio-technical systems.", ["HCI", "user study", "participatory"]),
            LabelSpec("critical_policy_studies", "Governance, policy, ethics, accountability, or critical studies framing.", ["governance", "ethics", "accountability"]),
        ],
    ),
    DimensionSpec(
        dimension_id="industry",
        display_name="Industry Application",
        definition="The industry, sector, or applied setting where the paper's contribution can be used.",
        evidence_fields=["abstract", "application", "keywords"],
        labels=[
            LabelSpec("education", "Education, learning systems, training, assessment, or pedagogy.", ["student", "learning", "teaching"]),
            LabelSpec("healthcare", "Healthcare, medicine, public health, clinical support, or biomedical applications.", ["patient", "clinical", "health"]),
            LabelSpec("media_platforms", "Social media, online platforms, recommender systems, advertising, or content moderation.", ["platform", "social media", "moderation"]),
            LabelSpec("research_infrastructure", "Tools for scholarly search, literature review, research management, or scientific discovery.", ["literature", "paper", "scientific discovery"]),
        ],
    ),
    DimensionSpec(
        dimension_id="academic_lineage",
        display_name="Academic Lineage",
        definition="The prior concepts, methods, datasets, systems, or schools from which the paper inherits or extends ideas.",
        evidence_fields=["abstract", "related_work", "references"],
        labels=[
            LabelSpec("extends_prior_method", "The paper explicitly extends, improves, adapts, or replaces an earlier method."),
            LabelSpec("uses_established_benchmark", "The paper positions itself through an established dataset, benchmark, protocol, or evaluation lineage."),
            LabelSpec("bridges_two_streams", "The paper combines or transfers ideas between two research streams."),
            LabelSpec("introduces_new_lineage", "The paper claims a new framework, resource, or approach with weak direct predecessor evidence."),
        ],
    ),
    DimensionSpec(
        dimension_id="innovation_type",
        display_name="Innovation Type",
        definition="The kind of novelty claimed by the paper.",
        evidence_fields=["abstract", "contribution", "conclusion"],
        labels=[
            LabelSpec("method_innovation", "A new method, algorithm, model, or analytical procedure.", ["introduce", "propose", "present", "develop"]),
            LabelSpec("resource_innovation", "A new dataset, benchmark, software tool, corpus, or infrastructure resource."),
            LabelSpec("application_innovation", "A known method is applied to a new domain, task, population, or sector."),
            LabelSpec("theory_or_framework", "A new conceptual framework, non-hierarchical schema, theory, or explanatory model."),
            LabelSpec("evaluation_innovation", "A new evaluation protocol, metric, audit design, or comparison setup."),
        ],
    ),
]


def load_dimensions(path: str | Path | None = None) -> list[DimensionSpec]:
    if path is None:
        return DEFAULT_DIMENSIONS
    raw = read_json(path)
    if not isinstance(raw, list):
        raise ValueError("Dimension schema must be a JSON list.")
    return [_dimension_from_row(row) for row in raw]


def dimension_by_id(dimensions: list[DimensionSpec]) -> dict[str, DimensionSpec]:
    return {dimension.dimension_id: dimension for dimension in dimensions}


def _dimension_from_row(row: dict[str, Any]) -> DimensionSpec:
    return DimensionSpec(
        dimension_id=str(row["dimension_id"]),
        display_name=str(row.get("display_name") or row["dimension_id"]),
        definition=str(row.get("definition") or ""),
        evidence_fields=as_str_list(row.get("evidence_fields")),
        labels=[
            LabelSpec(
                label=str(label_row["label"]),
                definition=str(label_row.get("definition") or ""),
                aliases=as_str_list(label_row.get("aliases")),
                inclusion_criteria=as_str_list(label_row.get("inclusion_criteria")),
                exclusion_criteria=as_str_list(label_row.get("exclusion_criteria")),
            )
            for label_row in row.get("labels", [])
            if isinstance(label_row, dict) and label_row.get("label")
        ],
    )
