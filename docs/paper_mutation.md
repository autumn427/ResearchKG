# Reviewed paper update, delete, and version history

ResearchKG treats changes to an existing paper as reviewed graph mutations.
Every command is a dry run unless `--apply` is supplied. Update and delete both
run in one SQLite transaction with full foreign-key checking and a durable
before/after audit record.

## Replace a paper's derived graph state

The replacement JSON must contain the exact existing `paper_id`.

```bash
PYTHONPATH=src python -m cli update-paper \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --paper /path/to/replacement.json

PYTHONPATH=src python -m cli update-paper \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --paper /path/to/replacement.json \
  --apply \
  --output /path/to/update_report.json \
  --neo4j-delta-root /path/to/new_update_delta
```

The update removes the paper's stale outgoing graph state and replays its new
authors, institutions, venue, topics, explicit citations, and metadata. Shared
nodes are preserved. Author-institution evidence contributed by the old paper
is removed before the replacement evidence is merged.

## Soft delete a paper

Delete requires both `--apply` and an exact repeated identifier. This prevents
an accidental copy/paste deletion.

```bash
PYTHONPATH=src python -m cli delete-paper \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --paper-id zszwx:791890

PYTHONPATH=src python -m cli delete-paper \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --paper-id zszwx:791890 \
  --apply \
  --confirm-paper-id zszwx:791890 \
  --output /path/to/delete_report.json \
  --neo4j-delta-root /path/to/new_delete_delta
```

Delete is deliberately a tombstone operation. The paper node remains with
`lifecycle_status=deleted`, its full-text-search row and outgoing derived edges
are removed, and metadata nodes are deleted only when they have no remaining
relationships. Citations from other papers to the tombstone are retained so
the academic lineage does not break.

## Read version history

```bash
PYTHONPATH=src python -m cli paper-history \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --paper-id zszwx:791890

PYTHONPATH=src python -m cli paper-history \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --paper-id zszwx:791890 \
  --include-snapshots
```

`paper_mutation_runs` stores a monotonically increasing version number,
operation, source hash, before/after graph hashes, complete graph snapshots,
the mutation delta, and timestamp. Snapshot output is opt-in because it can be
large.

## Neo4j mutation package

When `--neo4j-delta-root` is supplied, the transaction emits an idempotent
package that performs operations in this order:

1. delete stale relationships by `edge_id`;
2. merge updated and newly introduced nodes;
3. merge current relationships;
4. delete listed nodes only if they are still disconnected.

Run `verify-neo4j-delta` before import. The current server has no running Neo4j
instance, so package generation and hashing are verified, while actual Neo4j
application remains explicitly `not_applied`.
