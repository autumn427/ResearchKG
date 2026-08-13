# Neo4j server deployment

The production-scale ResearchKG metadata graph runs in the
`researchkg-neo4j` Community Edition container. Database files and logs persist
under `data/runtime/neo4j/data/` and `data/runtime/neo4j/logs/` on the large
project volume; verification artifacts remain under `data/runtime/neo4j/`. Import CSV files remain under
`data/processed/zszwx/entity_graph_v02/neo4j/`.

The service binds only to loopback:

- Browser and HTTP: `127.0.0.1:7474`
- Bolt: `127.0.0.1:7687`

Create an SSH tunnel from Windows before opening the Browser:

```powershell
ssh -N -L 7474:127.0.0.1:7474 -L 7687:127.0.0.1:7687 zjc-online
```

Then open <http://127.0.0.1:7474/browser/>. The user is `neo4j`. The generated
password is stored only on the server in `.secrets/neo4j.env`; do not commit or
copy that file into reports.

## Operations

```bash
cd /path/to/ResearchKG

bash scripts/verify_neo4j.sh
docker ps --filter name=researchkg-neo4j
docker logs --tail 100 researchkg-neo4j
docker restart researchkg-neo4j
```

`scripts/deploy_neo4j.sh` is idempotent: it imports only when the persistent
`import_complete` marker and data volume are absent. It never overwrites an existing database.
The importer first validates the complete CSV dataset with a strict dry run.

This host uses a rootless Docker proxy, and its 20 GB Docker partition is too
small for a growing academic graph. The deployment script therefore uses
explicit `--mount type=bind` arguments backed by the project volume.
The import directory is mounted only by one-shot import containers; the runtime
container needs only the persistent data and log directories. If a platform restart
invalidates an old bind mount, the script preserves that stopped container under
a timestamped name and recreates the runtime container without touching its data
directory.

On 2026-08-09, the original Docker named volume was stopped, copied to the
project volume, and verified using identical SHA-256 manifests, 88/88 files, and
802,185,383 ordinary-file bytes before the old ResearchKG containers and named
volumes were removed. The verified migration manifests remain under
`data/runtime/neo4j/migration_20260809/`. This released about 1.2 GB on the
Docker partition. SQLite large-query temporary files are likewise directed to
`run/sqlite_tmp/` by the citation finalizer.

The formal initial import uses `neo4j-admin database import full`. Subsequent
single-paper changes use the reviewed Cypher packages produced by
`ingest-paper`, `update-paper`, or `delete-paper`.

## Imported production dataset

The current server database is the complete formal SQLite graph, not a sample:

| Metric | SQLite | Neo4j |
|---|---:|---:|
| Nodes | 113,915 | 113,915 |
| Relationships | 171,590 | 171,590 |

`scripts/verify_neo4j.sh` compares every node and relationship type against
SQLite, checks the unique `Entity.node_id` constraint, and confirms all indexes
are online. Its machine-readable report is
`data/runtime/neo4j/verification.json`.

The relationship total includes 4,197 audited paper-to-paper `CITES` edges and
75,847 provisional `REFERENCES_WORK` evidence edges. The latter point to 68,684
`ReferencedWork` nodes and are excluded from verified citation-lineage traversal.
Both relationship types retain their original bibliography sentence and
deterministic provenance metadata.

The viewer uses Neo4j's Query API for live status and search while retaining
SQLite as the bounded visualization source. Because both stores use the same
`node_id`, a Neo4j search result can be expanded through the existing viewer.

## Offline backup

Create a consistent backup before a schema change or bulk update:

```bash
cd /path/to/ResearchKG
bash scripts/backup_neo4j.sh
```

The script briefly stops Neo4j, dumps both `neo4j` and `system`, restarts and
verifies the service, and writes private dump files plus `SHA256SUMS` under
`data/backups/neo4j/<UTC timestamp>/`. These files contain project data and
credentials, so do not distribute them.
