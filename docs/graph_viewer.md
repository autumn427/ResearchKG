# ResearchKG read-only graph viewer

## Security model

The viewer uses only the Python standard library and opens `graph.db` with
SQLite `mode=ro`. All HTTP endpoints are `GET` requests. By default the server
binds to `127.0.0.1`; binding to a LAN or public address is rejected unless the
operator explicitly supplies `--allow-remote`.

The server keeps one `query_only` connection open and serializes database work.
This avoids repeatedly opening SQLite on network or mounted storage for every
HTTP request. Restart the viewer after replacing or rebuilding `graph.db`.

The production restart script currently opts into direct remote access with
`--host 0.0.0.0 --allow-remote`. The viewer is read-only but has no login
layer, so restrict port 8899 to trusted source addresses at the network edge.
Publish any direct endpoint through your own authenticated gateway.

An SSH tunnel remains available as a private fallback:

```powershell
ssh -N -L 8899:127.0.0.1:8899 -L 7474:127.0.0.1:7474 -L 7687:127.0.0.1:7687 user@your-server
```

The graph viewer is <http://127.0.0.1:8899>. The native Neo4j Browser is
<http://127.0.0.1:7474/browser/>.

## Interface

- The initial view is an aggregate node-type and relationship schema.
- Search accepts labels or exact node IDs and can filter by node type.
- The status bar compares the live Neo4j totals with SQLite and reports whether
  the two stores are synchronized.
- “Neo4j 实时检索” executes the search against the deployed graph database;
  selecting a result uses the shared node ID to render its neighborhood.
- A click shows properties and complete relationship counts.
- A double click adds a balanced one-hop sample to the current canvas.
- “以此为中心” replaces the canvas with the selected node neighborhood.
- Paper nodes can request degree-aware, explainable related-paper results.
- Paper details show incoming and outgoing `CITES` evidence, including the
  original bibliography string, resolved paper, direction, method, and confidence.
- The opinion-trace panel accepts a core viewpoint or a selected paper and
  renders a bounded 1–3 hop timeline. Verified direct citations are selected
  first and display direction plus the original bibliography sentence; metadata,
  lexical, and claim evidence remain visually distinguishable.
- The “引用谱系” panel traces a selected paper upward, downward, or in both
  independent directions for 1–3 layers. It renders only audited `CITES` edges
  and preserves their actual arrows, resolution method, confidence, and raw
  bibliography evidence.
- Verified citation candidates are ordered by citation confidence and the
  current confidence-weighted PageRank snapshot. PageRank is exposed as
  prioritization evidence and is never presented as a truth or quality score.
- Relationship checkboxes hide or reveal relation types without changing data.

The canvas keeps at most 300 nodes and a neighborhood request returns at most
100 edges. High-degree nodes are intentionally sampled so the browser is not
asked to render all 45,000-plus nodes at once.

## HTTP endpoints

| Endpoint | Purpose |
|---|---|
| `/api/health` | Read-only database health and totals |
| `/api/neo4j/status` | Live Neo4j health, version, index, and synchronization status |
| `/api/neo4j/search` | Live Neo4j label, ID, and type search |
| `/api/stats` | Node, relation, and search-index counts |
| `/api/citation-pipeline/status` | Live collected/imported counts, pending batch size, stage, and verified citation-network coverage |
| `/api/citation-pagerank/status` | PageRank snapshot, scoring coverage, convergence metadata, and top influential papers |
| `/api/schema` | Aggregated node-type structure |
| `/api/search` | Label, ID, and type search |
| `/api/neighborhood` | Balanced one-hop neighborhood |
| `/api/related` | Explainable related-paper retrieval |
| `/api/opinion-trace` | Bounded viewpoint or paper-seeded graph walk and timeline |
| `/api/citation-lineage` | Audited incoming/outgoing paper citation lineage |
| `/api/citation-lineage/audit` | Citation-only coverage, connectivity, and evidence quality |

The service returns restrictive content-security, framing, referrer, and MIME
headers. It does not enable CORS and does not include external JavaScript or CSS.

The same status is available to operators without opening the viewer:

```bash
PYTHONPATH=src python3 -m cli citation-pipeline-status \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --references data/raw/zszwx/references_20260808.jsonl \
  --output outputs/citation_pipeline_status.json
```

Recompute and synchronize citation PageRank after citation changes:

```bash
PYTHONPATH=src python3 -m cli build-citation-pagerank \
  --db data/processed/zszwx/entity_graph_v02/graph.db --apply \
  --output outputs/pagerank/citation_pagerank_current.json
PYTHONPATH=src python3 -m cli sync-citation-pagerank-neo4j \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --neo4j-env .secrets/neo4j.env --apply
```
