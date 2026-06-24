# ResearchKG Design

ResearchKG is a scholarly provenance and lineage graph system.

The active model is:

- papers are first-class graph nodes;
- dimensions are independent label axes, not tree levels;
- dimension labels are graph nodes;
- lineage edges explain how a paper belongs to a field, uses a method, inherits from a school, applies to an industry, or introduces an innovation;
- citation data is optional and must not block the core attach workflow.

## Data Contracts

Paper input records use `researchkg.paper_input.v1`. Required fields are:

- `paper_id`
- `title`
- at least one of `abstract`, `summary`, `text`, `full_text`, or `body_text`

Optional fields include `keywords`, `references`, `authors`, `institutions`,
`venue`, and `year`. OpenAlex-specific references, author ids, institution ids,
and citation ids are optional.

Paper profile records use `researchkg.paper_profile.v1`. Every profile contains:

- `paper_id`
- `title`
- `summary`
- `contributions`
- `dimension_labels`
- `entities`
- `metadata`

Each non-unknown dimension label must carry direct evidence. LLM mode is an
explicit CLI mode and fails loudly if credentials, model, or JSON output are
invalid.

Attach reports use `researchkg.attach_report.v1`. Candidate records use
`researchkg.attach_candidate.v1`. Candidate retrieval is deterministic and ranks
existing graph nodes from:

- exact shared dimension labels;
- shared dimension axes;
- existing paper nodes connected to shared labels;
- token overlap between the new paper profile and node labels/metadata.

LLM attach adjudication is optional and explicit. The LLM can only attach the
new paper node to retrieved candidate nodes, must use an accepted relation type,
and must provide evidence quotes found in profile label evidence or the paper
title. Generated summaries are not treated as original evidence for accepting
attach edges. Invalid targets, invalid relation types, and unsupported evidence
go to the review queue instead of becoming graph edges.

Active dimensions:

- `research_field`
- `method`
- `research_school`
- `industry`
- `academic_lineage`
- `innovation_type`

Accepted relation types:

- `cites`
- `extends`
- `uses_method`
- `compares_with`
- `inherits_from`
- `belongs_to_field`
- `belongs_to_school`
- `applies_to_industry`
- `introduces_innovation`

The inherited classification-tree/evolution runtime is not part of this active workspace.
