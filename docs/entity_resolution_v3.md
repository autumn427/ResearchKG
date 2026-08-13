# Entity resolution V3: automatic rules plus conservative AI

ResearchKG V3 resolves duplicate author and institution records without an
operator queue. Source nodes and edges remain unchanged; only a reversible
canonical map is added for records that pass strict automatic checks.

## Automatic decision flow

1. Candidate blocking uses normalized names, declared aliases and former or
   short names, declared/generated pinyin, and conservative institution suffix
   variants.
2. Evidence combines external identifiers, source codes, shared institutions,
   exact or rare coauthors, shared papers, publication ranges, venue, topic,
   field, method, school, industry and innovation dimensions.
3. Hard identifier or time conflicts are kept separate automatically.
4. Stable matching identifiers, or an exact name with two independent context
   signals, may be canonicalized by a strong rule.
5. Medium-evidence candidates are judged twice by the configured JSON LLM at
   temperature zero. A merge requires two `same_entity` votes and a minimum
   confidence of 0.90 in both votes.
6. `different_entity`, `insufficient`, missing/invalid output, disagreement,
   timeout, or low confidence all keep the source records separate.

The AI decides identity, not topical similarity. Same spelling, same pinyin,
same institution or similar research themes alone cannot justify a merge.
Different `source_code` values are advisory because each source can have its
own namespace; conflicts in ORCID, OpenAlex, Semantic Scholar, ROR or GRID are
hard evidence.

![Automatic AI entity resolution flow](entity_resolution_ai_flow.svg)

## Audit and rollback

Every current decision points to an immutable `entity_resolution_outcomes`
record containing the policy, model, prompt version, evidence snapshot and
model response. `entity_resolution_current_outcomes` selects the active record,
and `entity_canonical_map` stores only canonicalized links. The web API does not
expose credentials, prompts, reviewer names, or legacy reasons.

During the one-time migration, existing V2 decisions are converted to
`legacy_confirmed_v2` outcomes. Their original tables are renamed to
`legacy_entity_resolution_decisions_v2` and
`legacy_entity_resolution_assessments_v2`. They are not read by V3 and can be
restored from the database backup if rollback is required.

Three operational views apply the active map without rewriting the base graph:

- `entity_resolved_members`: raw record, canonical record, role and cluster size.
- `entity_resolved_edges`: raw and resolved endpoints plus introduced self-loop flag.
- `entity_resolved_edge_groups`: canonical relation groups with evidence counts.

## Commands

```bash
PYTHONPATH=src python -m cli resolve-entity-candidates \
  --db data/processed/zszwx/entity_graph_v02/graph.db --apply

PYTHONPATH=src python -m cli auto-resolve-entities \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --llm-env .secrets/llm.env \
  --ai-votes 2 --min-ai-confidence 0.90 --apply

PYTHONPATH=src python -m cli entity-resolution-status \
  --db data/processed/zszwx/entity_graph_v02/graph.db

PYTHONPATH=src python -m cli entity-resolution-cluster \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --entity-id author:...

PYTHONPATH=src python -m cli sync-entity-resolution-neo4j \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --neo4j-env .secrets/neo4j.env --apply
```

Neo4j synchronization only updates `canonical_id`, role, cluster-size and
version properties on author/institution nodes. It never creates or deletes
base nodes or relationships.
