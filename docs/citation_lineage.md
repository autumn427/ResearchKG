# Audited citation lineage

The citation-lineage layer traces only explicit, audited `Paper-[:CITES]->Paper`
relationships. It never converts shared authors, institutions, topics, venues,
or lexical similarity into citation or intellectual-inheritance claims.

## Trace a paper

Trace sources cited by a paper (`ancestors`), papers that cite it
(`descendants`), or both independent branches:

```bash
PYTHONPATH=src python -m cli trace-citation-lineage \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --paper-id zszwx:797053 \
  --direction ancestors \
  --depth 3 \
  --branching 8 \
  --max-nodes 80 \
  --output data/processed/zszwx/citation_lineage_demo.json
```

The result retains the actual citation direction, reference ordinal, resolution
method and confidence, provenance version, and original bibliography sentence.
Depth is restricted to 1–3. `branching` and `max_nodes` provide hard safety
limits, and `summary.truncated` states when a dense neighborhood was cut off.

In `both` mode, ancestor paths continue only through outgoing citations and
descendant paths continue only through incoming citations. The traversal does
not alternate direction at deeper layers, which prevents a sibling paper that
merely cites the same source from being mislabeled as a descendant.

## Audit citation coverage

```bash
PYTHONPATH=src python -m cli audit-citation-lineage \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --top-limit 10 \
  --output data/processed/zszwx/citation_lineage_audit.json
```

The production audit after the cumulative 1,600-source-paper batch reports:

| Metric | Value |
|---|---:|
| Corpus papers | 20,654 |
| Audited citation edges | 1,320 |
| Papers in the citation-only network | 1,464 |
| Citation-network paper coverage | 7.0882% |
| Citation weak components | 240 |
| Papers in the largest component | 649 |
| Chronology violations | 0 |
| Edges missing bibliography evidence | 0 |

Coverage is expected to rise as more source reference lists are collected and
resolved. A weak component is a structural citation cluster, not proof of a
research school. A citation itself also does not prove support, contradiction,
or intellectual inheritance; those interpretations require claim evidence and
human review.

## Viewer endpoints

- `/api/citation-lineage`: bounded paper-seeded lineage for visualization;
- `/api/citation-lineage/audit`: citation-only coverage and quality metrics.

The viewer's “引用谱系” panel provides direction and depth controls. Nodes are
laid out by lineage role and hop depth, then ordered by publication year within
each layer. Every `CITES` edge retains its source-to-target arrow and original
reference-list evidence.
