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
