# Experiment Log 2026-06-24

## Scope

- Project: ResearchKG
- Purpose: remove the inherited classification-tree runtime and start the active codebase around scholarly provenance and lineage graph construction.
- Status: active runtime rebuilt; verification commands pass.

## Inputs

- Code path: `/vepfs-mlp2/c20250513/241404044/users/roytian/ResearchKG`
- Prior migrated code: active `src/`, `tests/`, `scripts/`, `configs/`, `task_specs/`, and `docs/` inherited from the cleaned evolution pipeline.

## Changes

- Removed the inherited classification-tree/evolution runtime from the active workspace.
- Created active modules:
  - `src/models.py`
  - `src/provenance_schema.py`
  - `src/paper_profile.py`
  - `src/lineage_graph.py`
  - `src/paper_attach.py`
  - `src/pipeline.py`
  - `src/cli.py`
  - `src/fileio.py`
- Added provenance dimension config at `configs/provenance_dimensions/default.json`.
- Added prompt specs for paper profile extraction and attach decisions under `task_specs/prompts/`.
- Added `docs/researchkg_design.md`.
- Added core fixtures and tests under `tests/`.
- Updated `README.md` and `pyproject.toml` so the active runtime no longer points at the inherited pipeline.

## Design Decision

ResearchKG should not use a classification tree as the active organizing concept. The active graph uses:

- paper nodes;
- independent provenance dimensions;
- dimension-label nodes;
- evidence-backed lineage edges.

Citation, author, and institution data remain optional. If OpenAlex metadata is incomplete, the core profile and attach flow still works from paper text and available metadata.

## Verification

Commands:

```bash
PYTHONPATH=src python -m py_compile $(find src tests -type f -name '*.py')
PYTHONPATH=src python -m pytest -q
PYTHONPATH=src python -m cli profile-papers --papers tests/fixtures/papers.jsonl --output /tmp/researchkg_profiles.jsonl
PYTHONPATH=src python -m cli build-graph --profiles /tmp/researchkg_profiles.jsonl --output-root /tmp/researchkg_graph
PYTHONPATH=src python -m cli attach-paper --paper tests/fixtures/papers.jsonl --graph-root /tmp/researchkg_graph
```

Results:

- Python compile: passed.
- Pytest: `5 passed`.
- CLI profile command wrote `/tmp/researchkg_profiles.jsonl` with 2 profiles.
- CLI graph and attach commands wrote graph files and per-paper attach reports under `/tmp/researchkg_graph`.

## Next Steps

- Replace deterministic paper-profile bootstrap with LLM-backed extraction using the same output schema.
- Add attach adjudication with candidate retrieval and explicit rejected alternatives.
- Add evaluation fixtures for label accuracy, attach@k, relation precision, and quote validity.

### 2026-06-24 CST - Phase 1 And Phase 2 Scaffold

- Goal: implement formal data contracts and explicit LLM-backed paper profile extraction.
- Actions taken:
  - added schema version constants and contract validation;
  - added OpenAI-compatible JSON LLM client;
  - added LLM paper profile extraction with output normalization and schema validation;
  - added `--profile-mode llm` and LLM connection flags to `profile-papers`;
  - preserved deterministic profile mode as a bootstrap/testing mode, not as a silent fallback.
- OpenAlex policy: author, institution, reference, and citation fields remain optional and are not required for profile extraction.
- Verification:
  - `PYTHONPATH=src python -m py_compile $(find src tests -type f -name '*.py')`: passed.
  - `PYTHONPATH=src python -m pytest -q`: `9 passed`.
  - deterministic CLI `profile-papers -> build-graph -> attach-paper`: passed under `/tmp/researchkg_phase12`.
  - `git diff --check`: passed.

### 2026-06-24 CST - Phase 3 Attach Retrieval And LLM Adjudication

- Goal: add candidate retrieval and explicit LLM-backed attach adjudication without depending on OpenAlex citation completeness.
- Actions taken:
  - added `src/paper_retrieval.py` for deterministic attach candidate recall;
  - added `src/paper_attach_llm.py` for LLM attach prompt rendering and strict output filtering;
  - extended `attach-paper` with `--profile-mode`, `--attach-mode`, `--candidate-limit`, and LLM connection flags;
  - updated attach reports with candidate nodes, base edge ids, LLM attach edge ids, review queue, and optional LLM record path;
  - limited accepted LLM attach evidence to profile label evidence quotes or paper titles, not generated summaries;
  - preserved deterministic attach as a bootstrap/testing mode and made LLM attach fail loudly when no client is configured.
- OpenAlex policy: candidate retrieval and attach adjudication use only paper profiles and existing graph nodes/edges. Citation ids and OpenAlex references remain optional.
- Verification:
  - `PYTHONPATH=src python -m py_compile $(find src tests -type f -name '*.py')`: passed.
  - `PYTHONPATH=src python -m pytest -q`: `13 passed`.
