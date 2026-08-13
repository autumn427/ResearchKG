# Audited citation enrichment

ResearchKG collects reference-list metadata from the public ZSZWX detail API
separately from the search-metadata crawler. The raw reference sentence is the
primary evidence and is never replaced by an inferred citation.

The crawler holds `references_*.jsonl.lock` for the complete run. A second
writer fails before making a network request, preventing interleaved JSONL
writes. Each appended record is flushed, fsynced, reopened, and compared
byte-for-byte before the crawler advances. On the production server, Supervisor runs
`scripts/continue_citation_collection.sh`; the script resumes by source paper ID
and performs an audited import after each completed batch. The default production
microbatch is 500 source papers, so Neo4j, PageRank, the lineage audit, and the
evaluation report are refreshed several times during a long collection run.
Production collection requests up to 40 bibliography rows per page while
retaining the 1.2-second inter-page delay; this reduces total API requests
without increasing request concurrency.

A persistent endpoint error for one paper is appended to the verified
`references_*.jsonl.failures.jsonl` audit stream instead of terminating the
whole batch. The source paper is retried after a six-hour cooldown; other papers
continue immediately. Failed records never enter citation enrichment as empty
reference lists.

If the crawler process itself exits because of a transport or runtime failure,
the production loop retries the resumable batch with a bounded 30-to-300-second
backoff. Supervisor is also configured to restart the collection service only
after unexpected exits; a clean all-papers-complete exit is not restarted.
SIGTERM and SIGINT are handled as graceful stop requests: a verified append is
allowed to finish, a partially fetched paper is left for the next resumable run,
and the summary records `stopped_early=true`. Supervisor allows up to 180 seconds
for an in-flight request and durable append to reach this clean boundary.

To publish a partial microbatch before the normal batch boundary, use the
audited on-demand importer. Its second argument is the minimum pending record
count; below that threshold it exits without stopping collection:

```bash
bash scripts/import_pending_citations.sh "$(pwd)" 100
```

The script cleanly stops the crawler, takes the shared pipeline lock, snapshots
and backs up SQLite, imports and syncs citation changes, refreshes PageRank and
evaluation reports, verifies database integrity, then restarts collection even
when an intermediate command fails.

## Workflow

Collect a bounded, rate-limited, resumable batch:

```bash
PYTHONPATH=src python -m cli crawl-zszwx-references \
  --papers data/raw/zszwx/papers_full_20260805.jsonl \
  --output data/raw/zszwx/references_20260808.jsonl \
  --max-papers 100 \
  --page-size 10 \
  --delay-seconds 1.2
```

Plan conservative resolution without changing the graph:

```bash
PYTHONPATH=src python -m cli enrich-citations \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --references data/raw/zszwx/references_20260808.jsonl
```

After reviewing the counts and creating a database backup, apply and synchronize:

```bash
bash scripts/backup_sqlite_graph.sh

PYTHONPATH=src python -m cli enrich-citations \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --references data/raw/zszwx/references_20260808.jsonl \
  --only-new --apply \
  --output data/processed/zszwx/citation_enrichment_20260808.json

PYTHONPATH=src python -m cli sync-citations-neo4j \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --neo4j-env .secrets/neo4j.env \
  --apply
```

For routine batches, pass the enrichment and reattachment reports to synchronize
only affected source papers. Global SQLite and Neo4j counts are still compared
after the incremental write:

```bash
PYTHONPATH=src python -m cli sync-citations-neo4j \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --neo4j-env .secrets/neo4j.env \
  --source-report data/evaluations/citation_enrichment_current.json \
  --source-report data/evaluations/reference_reattachment_current.json \
  --batch-size 500 --apply
```

For an append-only file that may still be receiving records, create a validated
snapshot before an interim import. The command publishes only complete UTF-8
JSON objects, reopens the result, and verifies its record count and SHA-256:

```bash
PYTHONPATH=src python -m cli snapshot-jsonl \
  --source data/raw/zszwx/references_20260808.jsonl \
  --output /root/researchkg_references_snapshot_current.jsonl \
  --report data/evaluations/citation_snapshot_current.json
```

`enrich-citations --only-new` compares each canonical record SHA-256 and
`resolver_version` with `citation_source_records`, processing new, changed, or
policy-stale source papers. Pre-version production rows were migrated as
`researchkg.citation_resolver.v1`. The current
`researchkg.citation_resolver.v2` policy therefore caused one audited reprocess
of the historical evidence; subsequent unchanged v2 rows are skipped. A future
policy bump will likewise reprocess unchanged evidence instead of silently
retaining obsolete results.

When a paper is added after its bibliography placeholder was created, preview
and apply the audited reattachment pass:

```bash
PYTHONPATH=src python -m cli reattach-references \
  --db data/processed/zszwx/entity_graph_v02/graph.db

PYTHONPATH=src python -m cli reattach-references \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --apply \
  --output data/evaluations/reference_reattachment_current.json

PYTHONPATH=src python -m cli sync-citations-neo4j \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --neo4j-env .secrets/neo4j.env --apply
```

`ingest-paper` runs the same pass automatically for the newly inserted paper.
Its report sets `neo4j_citation_sync_required=true` when old provisional edges
were rewired, because those changes affect older source nodes as well as the new
paper's delta package.

Run `bash scripts/verify_neo4j.sh` after synchronization.

If a terminated legacy writer leaves a malformed physical row, stop the
Supervisor collector and run the repair utility. It creates a byte-for-byte
backup and SHA-256 record before atomically retaining only rows that pass UTF-8,
JSON, and `source_paper_id` validation:

```bash
python3 scripts/repair_reference_jsonl.py \
  --path data/raw/zszwx/references_20260808.jsonl \
  --backup-dir data/backups/raw \
  --report data/evaluations/reference_jsonl_repair_current.json \
  --apply
```

Verify citation hashes, evidence, endpoint types, and publication chronology:

```bash
python3 scripts/verify_citations.py \
  --db data/processed/zszwx/entity_graph_v02/graph.db
```

## Resolution policy

A `Paper-[:CITES]->Paper` edge is created only when all conditions hold:

1. the source API returned an explicit bibliography string;
2. a paper title is either an exact normalized match inside that string or a
   strict joint title-author-year[-venue] match;
3. the matched metadata identifies exactly one corpus paper and clears the
   configured similarity margin;
4. the target is not the source paper; and
5. the target publication year is not later than the source publication year.

Quoted-title matches receive confidence `0.99`; exact unquoted title matches
receive `0.97`. Joint-match confidence is derived from its title, author, year,
venue, and candidate-margin evidence and is recorded with the method. These
values describe entity-resolution strength, not scholarly importance or truth.

When punctuation or a small title variant prevents exact matching, the resolver
may use a joint candidate only if publication year and at least one author match,
title similarity is at least `0.94`, or at least `0.88` with an exact venue match.
The top candidate must exceed the runner-up by at least `0.03`. Joint matches are
recorded separately as `joint_title_author_year[_venue]` and never replace the
original bibliography sentence.

Resolver v2 also recognizes an explicit repeated-author marker such as `——` or
`同上`. For matching only, it may inherit the parsed author of the immediately
preceding bibliography entry. It must still pass the strict title, year, venue,
chronology, uniqueness, and margin checks above. The raw marker-bearing sentence
is retained unchanged, and the result is recorded separately as
`joint_title_inherited_author_year[_venue]`. The first production v2 reprocess
resolved two such references; it did not infer an author when no prior entry was
available.

Unresolved and ambiguous records with an extractable title become provisional
`ReferencedWork` nodes connected through `Paper-[:REFERENCES_WORK]->ReferencedWork`.
This relation proves only that the bibliography contains the work; it is kept
separate from verified paper-to-paper `CITES` edges and is never used as academic
lineage evidence. Records without a usable title, self references, and chronology
conflicts remain audit-only. Every status remains in `citation_resolution_audit`
with the raw reference text, source paper, ordinal, candidates, method, and
status. Imported source payloads and SHA-256 hashes are stored in
`citation_source_records`.

A provisional node is promoted to a verified `Paper` target only when its
normalized title identifies exactly one corpus paper, its parsed year agrees
with the paper year when both exist, it is not a self reference, and the target
does not postdate the citing paper. The original raw bibliography sentence and
resolution ID move onto the new `CITES` edge, while
`citation_resolution_audit` is updated with method
`reattach_exact_title_year` or `reattach_unique_exact_title`. Duplicate-title,
year-conflict, and chronology-conflict cases remain provisional. Every applied
pass is recorded in `reference_reattachment_runs`, and repeated runs are
idempotent.

Neo4j relationships retain the raw evidence as JSON, the resolution method,
reference ordinals, and provenance version `zszwx_detail_reference_v1`. Re-running
the same batch replaces only relationships created by this provenance workflow.

## Current provisional bibliography layer (2026-08-10 CST)

| Metric | Count |
|---|---:|
| Source papers with imported reference lists | 11,338 |
| Audited bibliography strings | 198,069 |
| Verified bibliography strings | 6,744 |
| Verified paper-to-paper `CITES` edges | 6,673 |
| Provisional `ReferencedWork` nodes | 122,865 |
| `REFERENCES_WORK` evidence edges | 141,189 |
| Papers participating in the verified citation network | 5,397 |
| Verified citation-network paper coverage | 26.13% |

SQLite and Neo4j both contain 168,096 nodes and 239,408 relationships after this
layer is synchronized. Twelve audited reattachment passes have run; the latest
found no safe provisional edge to promote. The post-run safe reattachment
backlog is zero. All 6,673 verified citation edges
retain raw evidence, and the audit reports zero
chronology violations. The remaining audit-only records have no safely
extractable title, remain ambiguous, or violate a resolution guardrail rather
than becoming low-quality graph assertions.

The coverage forecast uses finalized evaluation snapshots rather than raw-file
growth. Across the latest three import intervals, 1,500 additional source
records added 295 papers to the verified network, a weighted marginal gain of
`0.196667` network papers per imported source. At the current 5,397 / 20,654
network papers, the 30% gate requires 800 more network papers. The medium-
confidence extrapolation estimates 4,068 additional source records, with an
observed interval range of 3,884–4,256. The estimate is refreshed after every
finalized batch and is explicitly not a completion promise; resolver yield may
decline as easier matches are exhausted.

Near-title candidates that do not satisfy the automatic resolver's strict
identity rules can be exported to a manual-review queue without creating graph
edges:

```bash
PYTHONPATH=src python -m cli citation-candidate-review \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --minimum-similarity 0.94 --limit 500 \
  --output data/evaluations/citation_candidate_review_current.json
```

The queue records title similarity, candidate margin, year/author/venue support,
the raw bibliography sentence, and a high/medium review tier. Every item carries
`automatic_edge_created=false`; approval still requires checking the original
reference against the target paper metadata.

After the first v2 reprocess, the queue scanned 175,360 unresolved references,
including 134,607 with an extractable title, and returned zero high/medium
candidates. A former medium candidate containing `——` was resolved by the new
strict repeated-author rule and now has a verified evidence-bearing `CITES`
edge rather than a manual approval.

The 2026-08-09 interim run also detected one malformed physical JSONL row. The
collector was stopped, the full original was retained under
`data/quarantine/citation_corruption_20260809T174313Z`, 7,123 valid unique rows
were rebuilt and checksum-verified, and collection then resumed with verified
per-record appends. No malformed row was imported into SQLite.

A later clean-stop validation found one additional pre-hardening malformed row
at physical line 8,217. Its bytes and SHA-256 were recorded, the original file
was retained under `data/quarantine/citation_corruption_20260809T190554Z`, and
8,309 valid rows were rebuilt with SHA-256
`78df58d2331aab45f849b7a038d13da461bf069749ed6e27369dccdfd34c92c2`.
The live SIGTERM test then stopped at exactly 8,342 verified rows, reported
`stopped_early=true`, produced zero invalid records, and resumed collection.

## First production batch (2026-08-08)

| Metric | Count |
|---|---:|
| Source papers collected | 100 |
| Bibliography strings | 1,466 |
| Exact resolved `CITES` edges | 45 |
| Unresolved evidence retained for later matching | 1,421 |
| Ambiguous matches | 0 |
| Chronology conflicts | 0 |

After synchronization, both SQLite and Neo4j contain 45,161 nodes and 76,364
relationships. The web viewer displays `CITES` in the schema and exposes the
reference-list sentence, direction, target paper, method, and confidence in the
selected paper's “引用证据” panel.

## Expanded production batch (2026-08-09, cumulative)

| Metric | Count |
|---|---:|
| Source papers collected | 1,600 |
| Bibliography strings | 29,589 |
| Resolved bibliography strings | 1,327 |
| Unique audited `CITES` edges | 1,320 |
| Exact unquoted-title resolutions | 924 |
| Exact quoted-title resolutions | 387 |
| Joint title-author-year-venue resolutions | 15 |
| Joint title-author-year resolutions | 1 |
| Unresolved evidence retained for later matching | 28,255 |
| Ambiguous matches rejected | 5 |
| Chronology conflicts rejected | 1 |
| Self references rejected | 1 |

The 1,327 resolved bibliography strings collapse to 1,320 unique edges because
some source-target pairs appear more than once. After synchronization, SQLite
and Neo4j both contain 45,161 nodes and 77,639 relationships. The cumulative
raw JSONL contains 1,600 valid, unique source records and has SHA-256
`6641ab9e66acbced83b9eecde17761e42d9667537c09400173b2053e8144b8b1`.
