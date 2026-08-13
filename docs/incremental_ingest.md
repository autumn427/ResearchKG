# Incremental paper ingest V1

`ingest-paper` adds exactly one new paper to an existing SQLite entity graph.
The command is dry-run by default and requires `--apply` before it writes.

```bash
PYTHONPATH=src python -m cli ingest-paper \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --paper /path/to/new_paper.json

PYTHONPATH=src python -m cli ingest-paper \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --paper /path/to/new_paper.json \
  --apply \
  --output /path/to/ingest_report.json
```

The V1 contract is deliberately insert-only. A duplicate `paper_id` is reported
without changing the graph. New metadata nodes and paper edges are inserted in
one transaction; an existing author-institution edge merges paper-level
evidence instead of overwriting it. References are resolved to an existing paper
when the input matches its node ID, title, or reference number. The paper search
index and an `incremental_ingest_runs` audit table are updated in the same
transaction.

V1 does not update or delete existing papers, modify Neo4j directly, infer a
citation when the input has no explicit reference, or run LLM extraction.
Existing-paper updates, soft deletion, version history, and reviewed Neo4j
mutation packages are documented in
[`paper_mutation.md`](paper_mutation.md).
