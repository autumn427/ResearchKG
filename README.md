# ResearchKG

ResearchKG is the working codebase for multi-dimensional scholarly provenance
and research lineage graph construction.

The active implementation is built around papers, provenance dimensions, and
lineage graph edges:

- define multi-dimensional provenance schemas for papers;
- extract paper profiles, dimension labels, entities, and evidence from literature;
- build paper and dimension-label lineage graph artifacts;
- attach new papers into the graph with explainable evidence;
- support evaluation, reporting, and visualization workflows.

## Layout

```text
src/          Active ResearchKG modules.
configs/      Provenance dimension schemas.
task_specs/   LLM prompt templates for paper profiling and attach decisions.
tests/        Core regression tests.
docs/         Current design notes and migration logs.
```

Sensitive local configuration and generated experiment artifacts are not copied
into this repository. Keep API keys under ignored local paths or environment
variables.

## Quick Checks

```bash
PYTHONPATH=src python -m py_compile $(find src tests -type f -name '*.py')
PYTHONPATH=src python -m pytest -q
```

## CLI

```bash
PYTHONPATH=src python -m cli profile-papers --papers tests/fixtures/papers.jsonl --output /tmp/researchkg_profiles.jsonl
PYTHONPATH=src python -m cli build-graph --profiles /tmp/researchkg_profiles.jsonl --output-root /tmp/researchkg_graph
PYTHONPATH=src python -m cli attach-paper --paper tests/fixtures/papers.jsonl --graph-root /tmp/researchkg_graph
```

LLM profile extraction and LLM attach adjudication are explicit and do not
silently fall back:

```bash
PYTHONPATH=src python -m cli profile-papers \
  --papers tests/fixtures/papers.jsonl \
  --output /tmp/researchkg_profiles.jsonl \
  --profile-mode llm \
  --llm-model Qwen3-235B-FP8 \
  --llm-base-url http://127.0.0.1:8001/v1 \
  --llm-api-key-env RESEARCHKG_LLM_API_KEY

PYTHONPATH=src python -m cli attach-paper \
  --paper tests/fixtures/papers.jsonl \
  --graph-root /tmp/researchkg_graph \
  --attach-mode llm \
  --candidate-limit 24 \
  --llm-model Qwen3-235B-FP8 \
  --llm-base-url http://127.0.0.1:8001/v1 \
  --llm-api-key-env RESEARCHKG_LLM_API_KEY
```

Attach reports include retrieved candidates, accepted base dimension edges,
accepted LLM attach edges, and a review queue for rejected or uncertain edges.

Installed entry point:

```bash
researchkg --help
```

## Entity graph data layer

Build an idempotent paper/author/institution/venue/topic graph. The command
creates JSONL interchange files, a directly queryable SQLite database, and
Neo4j bulk-import CSV files. Every relationship retains its source paper and
evidence field path.

```bash
PYTHONPATH=src python -m cli build-entity-graph \
  --papers data/raw/zszwx/papers_full_20260805.jsonl \
  --output-root data/processed/zszwx/entity_graph_v01

PYTHONPATH=src python -m cli query-entity-graph \
  --db data/processed/zszwx/entity_graph_v01/graph.db \
  --query 知识图谱 \
  --limit 5
```

The metadata graph does not infer citation or intellectual-lineage edges when
the source record contains no references. Those relations require a separate
citation/full-text source and are kept distinct from verified metadata edges.

For the local Neo4j browser, startup command, security settings, and example
Cypher queries, see [`docs/neo4j_local.md`](docs/neo4j_local.md).
The verified V0.2 graph counts and remaining lineage-data boundary are recorded
in [`docs/graph_v02_audit.md`](docs/graph_v02_audit.md).

### Incremental single-paper indexing

Plan an insert-only update first, then apply it explicitly after reviewing the
delta:

```bash
PYTHONPATH=src python -m cli ingest-paper \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --paper /path/to/new_paper.json

PYTHONPATH=src python -m cli ingest-paper \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --paper /path/to/new_paper.json \
  --apply \
  --output /path/to/ingest_report.json \
  --neo4j-delta-root /path/to/new_delta_package

PYTHONPATH=src python -m cli verify-neo4j-delta \
  --delta-root /path/to/new_delta_package
```

The transaction inserts new nodes and paper edges, merges rather than
overwrites author-institution evidence, resolves explicit references to known
papers, automatically rewires older provisional bibliography nodes that now
uniquely match the new paper, refreshes paper full-text search, and writes an
ingest audit record.
Duplicate paper IDs are rejected without mutation. See
[`docs/incremental_ingest.md`](docs/incremental_ingest.md).
When `--neo4j-delta-root` is supplied, the same transaction also emits a
hash-verified, idempotent Neo4j `MERGE` package. When the ingest report sets
`neo4j_citation_sync_required=true`, run `sync-citations-neo4j` as well because
the reattachment changes older source-paper edges outside the new-paper delta.
The production Neo4j service is running with persistent volumes and is checked
against SQLite after citation synchronization. See
[`docs/neo4j_incremental_sync.md`](docs/neo4j_incremental_sync.md).

### Existing-paper update, delete, and history

Existing papers use a separate reviewed workflow. Both update and delete are
dry runs by default; delete additionally requires an exact repeated paper ID.

```bash
PYTHONPATH=src python -m cli update-paper \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --paper /path/to/replacement.json

PYTHONPATH=src python -m cli delete-paper \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --paper-id zszwx:791890 \
  --apply \
  --confirm-paper-id zszwx:791890

PYTHONPATH=src python -m cli paper-history \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --paper-id zszwx:791890
```

Deletion keeps a tombstone paper node and incoming citations, removes the
paper's outgoing derived state and search row, subtracts only that paper's
author-institution evidence, and deletes metadata nodes only when disconnected.
Every applied mutation stores before/after snapshots and hashes in
`paper_mutation_runs`. See
[`docs/paper_mutation.md`](docs/paper_mutation.md).

### Connectivity and related-paper queries

Optimize an existing SQLite graph, audit its real connectivity, and retrieve
related papers without turning shared metadata into citation or lineage claims:

```bash
PYTHONPATH=src python -m cli optimize-entity-db \
  --db data/processed/zszwx/entity_graph_v02/graph.db

PYTHONPATH=src python -m cli audit-entity-graph \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --output data/processed/zszwx/entity_graph_v02/connectivity_audit.json

PYTHONPATH=src python -m cli related-papers \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --paper-id zszwx:791477 \
  --limit 10
```

Related-paper ranking places verified direct `CITES` neighbors first and retains
their direction, raw bibliography sentence, resolution method, and confidence.
For remaining candidates it uses degree-aware shared author, institution, venue,
topic, and profile-label evidence; a bounded character-trigram text index can
add lexical candidates. Non-citation scores are retrieval signals, not confidence
values or asserted scholarly relations. See
[`docs/connectivity_optimization.md`](docs/connectivity_optimization.md).

### Read-only web viewer

Start the dependency-free interactive viewer for direct remote access:

```bash
PYTHONPATH=src python -m cli serve-graph \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --host 0.0.0.0 \
  --port 8899 \
  --neo4j-env .secrets/neo4j.env \
  --allow-remote
```

The viewer is read-only but does not implement authentication. If it is
deployed beyond localhost, restrict network ingress to trusted source
addresses and publish the deployment URL through your own authenticated
gateway.

An SSH tunnel remains available as a private fallback:

```powershell
ssh -N -L 8899:127.0.0.1:8899 -L 7474:127.0.0.1:7474 -L 7687:127.0.0.1:7687 user@your-server
```

The viewer starts with an aggregate schema, supports SQLite and live Neo4j
search, synchronization status, pan, zoom,
one-hop expansion, relationship filtering, node details, explainable
related-paper results, citation-aware opinion-trace cards, and 1–3 layer audited
citation-lineage visualization. It opens the SQLite database in read-only mode and has
no write API. See [`docs/graph_viewer.md`](docs/graph_viewer.md).

### Production Neo4j

Deploy or verify the persistent server database with:

```bash
bash scripts/deploy_neo4j.sh
bash scripts/verify_neo4j.sh
bash scripts/backup_neo4j.sh
```

The current synchronized graph contains 45,161 nodes and 77,639 relationships,
including 1,320 audited `CITES` edges resolved from 29,589 bibliography strings
belonging to 1,600 source papers. Neo4j binds
only to server loopback ports `7474` and `7687`; use the SSH tunnel above and
open <http://127.0.0.1:7474/browser/>. Credentials stay in the server-only
`.secrets/neo4j.env`. See [`docs/neo4j_server.md`](docs/neo4j_server.md).

### Claim and signed paper relations

Extract exact claim sentences and explicit claim-level time spans from paper
abstracts, then score a bounded set of related-paper candidates with a Chinese
NLI model:

```bash
PYTHONPATH=src python -m cli extract-claims \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --max-claims 3

PYTHONPATH=src python -m cli score-claim-relations \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --paper-limit 20 \
  --candidate-limit 3 \
  --pair-limit 50 \
  --device cpu
```

The signed claim score is
`sqrt(E_ab * E_ba) - sqrt(C_ab * C_ba)`, so positive values indicate an
agreement/support tendency and negative values indicate a contradiction
tendency. Explicitly non-overlapping time scopes and NLI-neutral pairs are
stored as incomparable (`NULL`), not forced to zero. Directional probabilities,
exact evidence sentences, model revision, formula version, strongest positive
and negative claim pairs, and mixed-evidence flags are retained for audit.

The viewer's “论点关系” panel also shows a transparent evidence-completeness
proxy. It is not a truth score or peer-review grade. NLI thresholds are marked
uncalibrated until a project-specific labeled validation set is available. See
[`docs/claim_relations.md`](docs/claim_relations.md).

### Opinion-trace agent

Run a bounded, evidence-preserving 1–3 hop walk from a paper or core viewpoint:

```bash
PYTHONPATH=src python -m cli trace-opinion \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --query "数字经济" \
  --depth 2 \
  --branching 4 \
  --max-nodes 25 \
  --format markdown \
  --output data/processed/zszwx/opinion_trace_demo.md
```

The report orders selected papers as a timeline, prioritizes verified direct
citations, and retains citation direction and bibliography text, graph/lexical
selection evidence, extracted claim sentences, path scores, and any available
signed claim relation. Metadata and lexical paths remain retrieval evidence;
they are not rewritten as citation or intellectual-lineage assertions. See
[`docs/opinion_trace_agent.md`](docs/opinion_trace_agent.md).

### V2 semantic retrieval, entity resolution, and review generation

The V2 workflow adds a content-hash-based incremental embedding index, hybrid
graph/lexical/vector retrieval, a non-destructive entity-resolution review
queue, and an evidence-cited literature-review output. Direct citations retain
priority, while vector similarity is explicitly bounded as retrieval evidence
rather than lineage evidence. See
[`docs/v2_semantic_resolution_review.md`](docs/v2_semantic_resolution_review.md).

### V3 evidence-backed multidimensional labels

The production graph now has an idempotent title/abstract enrichment pass for
research fields, methods, explicit schools, application industries, and
innovation/contribution types. Every generated edge stores its matched source
snippet, JSON field path, rule ID, extractor version, content hash, and
confidence. Stale generated edges can be replaced without modifying manual or
model-authored labels.

```bash
PYTHONPATH=src python -m cli enrich-dimensions \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --output data/processed/zszwx/entity_graph_v02/dimension_enrichment_v1.json \
  --apply

PYTHONPATH=src python -m cli assess-entity-candidates \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --assessed-by reviewer-name \
  --apply
```

The assisted entity pass only triages pending candidates; it never creates a
canonical mapping. The current production counts, Neo4j synchronization
commands, Cypher examples, review decisions, and recovery point are documented
in [`docs/v3_dimension_enrichment_and_review.md`](docs/v3_dimension_enrichment_and_review.md).

### Fixed-gold evaluation and citation quality gates

Run reproducible operational gates and the versioned 38-case regression set:

```bash
PYTHONPATH=src python -m cli evaluate-system \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --gold configs/evaluation_gold_v1.jsonl \
  --semantic-model /tos-mlp-zgci/.researchkg_models/Erlangshen-Roberta-110M-NLI \
  --output data/evaluations/system_evaluation.json \
  --markdown-output data/evaluations/system_evaluation.md
```

The framework reports graph integrity, evidence and chronology gates, citation
network coverage, Recall@K/MRR/NDCG, reviewed entity decisions, required and
forbidden dimension labels, and Agent citation faithfulness. See
[`docs/evaluation_framework.md`](docs/evaluation_framework.md).

### Audited citation-lineage tracing

Trace only explicit citation edges upward to referenced sources, downward to
citing papers, or in both independent directions:

```bash
PYTHONPATH=src python -m cli trace-citation-lineage \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --paper-id zszwx:797053 \
  --direction ancestors \
  --depth 3 \
  --output data/processed/zszwx/citation_lineage_demo.json

PYTHONPATH=src python -m cli audit-citation-lineage \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --output data/processed/zszwx/citation_lineage_audit.json
```

Every returned edge retains citation direction, resolution metadata, confidence,
and the original bibliography sentence. The current production audit covers
1,464 of 20,654 papers with 1,320 citation edges; chronology violations and
missing raw evidence are both zero. See
[`docs/citation_lineage.md`](docs/citation_lineage.md).

## Public metadata collection

Collect a bounded batch from the public ZSZWX literature search endpoint. The
crawler is single-threaded, rate-limited, resumable, and does not log in or
download restricted full text:

```bash
PYTHONPATH=src python -m cli crawl-zszwx \
  --output data/raw/zszwx/papers.jsonl \
  --max-records 100 \
  --page-size 10 \
  --delay-seconds 1.5
```

Each JSONL row is compatible with the existing `profile-papers` command. Source
identifiers, detail URL, retrieval time, statistics, and a deterministic
deduplication key are retained in the `raw` object. A `.state.json` checkpoint
supports incremental continuation. Review the platform's current access and
content-use terms before increasing collection volume.

### Audited citation enrichment

Collect public reference-list metadata separately, then preview conservative
title resolution before applying any `CITES` edges:

```bash
PYTHONPATH=src python -m cli crawl-zszwx-references \
  --papers data/raw/zszwx/papers_full_20260805.jsonl \
  --output data/raw/zszwx/references_20260808.jsonl \
  --max-papers 100 \
  --page-size 10 \
  --delay-seconds 1.2

PYTHONPATH=src python -m cli enrich-citations \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --references data/raw/zszwx/references_20260808.jsonl \
  --only-new

PYTHONPATH=src python -m cli reattach-references \
  --db data/processed/zszwx/entity_graph_v02/graph.db
```

Only unique exact-title matches, or strict joint title-author-year[-venue]
matches, with valid publication chronology become graph edges. Every decision
retains the source bibliography string, matching method, and resolution status;
unresolved or ambiguous records remain auditable instead of being invented as
citations. See
[`docs/citation_enrichment.md`](docs/citation_enrichment.md).
