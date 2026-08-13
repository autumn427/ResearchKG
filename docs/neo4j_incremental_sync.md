# Neo4j incremental delta package

The server currently has no running Neo4j process and no listener on ports 7474
or 7687. ResearchKG therefore generates a reviewed, replayable package without
claiming that it has been imported.

```bash
PYTHONPATH=src python -m cli ingest-paper \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --paper /path/to/new_paper.json \
  --apply \
  --neo4j-delta-root /path/to/delta-package \
  --output /path/to/ingest-report.json

PYTHONPATH=src python -m cli verify-neo4j-delta \
  --delta-root /path/to/delta-package
```

The package contains:

- per-node-type CSV files;
- per-relationship-type CSV files, including the updated aggregated
  `AFFILIATED_WITH` evidence edge;
- `apply.cypher` with idempotent node and relationship `MERGE` statements;
- `verify.cypher` for post-import counts;
- `manifest.json` with expected counts and SHA-256 hashes.

Copy the complete package under `$NEO4J_HOME/import/<package-name>/`, review the
manifest and Cypher, run `apply.cypher`, then run `verify.cypher`. Package
generation and hashing are verified in this repository. Actual import remains
unverified until a target Neo4j instance is supplied.
