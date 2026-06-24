# ResearchKG Design

ResearchKG is a scholarly provenance and lineage graph system.

The active model is:

- papers are first-class graph nodes;
- dimensions are independent label axes, not tree levels;
- dimension labels are graph nodes;
- lineage edges explain how a paper belongs to a field, uses a method, inherits from a school, applies to an industry, or introduces an innovation;
- citation data is optional and must not block the core attach workflow.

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
