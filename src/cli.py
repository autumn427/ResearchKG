from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from claim_relations import (
    DEFAULT_NLI_MODEL,
    extract_claims_to_database,
    score_claim_relations,
)
from claim_graph import (
    claim_graph_status,
    materialize_claim_graph,
    sync_claim_graph_to_neo4j,
)
from citation_enrichment import (
    CitationCrawlConfig,
    crawl_zszwx_references,
    enrich_citations,
    sync_citations_to_neo4j,
)
from citation_coverage import forecast_from_evaluation_directory
from citation_candidate_review import audit_unresolved_citation_candidates
from citation_lineage import audit_citation_lineage, trace_citation_lineage
from citation_pagerank import (
    build_citation_pagerank,
    citation_pagerank_status,
    sync_citation_pagerank_to_neo4j,
)
from citation_pipeline import citation_pipeline_status
from entity_graph import build_entity_graph_from_jsonl, search_entity_graph
from dimension_enrichment import (
    dimension_enrichment_status,
    enrich_paper_dimensions,
    sync_dimensions_to_neo4j,
)
from entity_resolution import (
    entity_resolution_cluster_detail,
    entity_resolution_status,
    generate_entity_resolution_candidates,
    resolve_entities_automatically,
    sync_entity_resolution_to_neo4j,
)
from external_citation_alignment import (
    OpenAlexClient,
    OpenAlexConfig,
    align_external_citations,
)
from fileio import write_json, write_jsonl
from graph_citation_walk import graph_citation_walk
from graph_connectivity import audit_entity_graph, optimize_entity_database
from graph_viewer import serve_graph_viewer
from hybrid_retrieval import hybrid_related_papers
from incremental_graph import ingest_paper, load_single_paper
from jsonl_snapshot import snapshot_complete_jsonl
from reference_reattachment import reattach_provisional_references
from neo4j_delta import verify_neo4j_delta
from neo4j_http import Neo4jHTTPClient
from lineage_graph import graph_from_profiles, write_graph
from literature_review_agent import (
    generate_literature_review,
    render_literature_review_markdown,
)
from llm_client import LLMConfig, OpenAICompatibleJSONClient, load_json_llm_client
from opinion_trace_agent import render_trace_markdown, trace_opinion
from paper_mutation import delete_paper, paper_history, update_paper
from paper_attach import attach_papers
from paper_profile import build_paper_profile, load_papers
from paper_profile_llm import build_paper_profile_with_llm
from provenance_schema import load_dimensions
from retrieval_evaluation_pool import build_retrieval_review_pool
from retrieval_review_workflow import (
    evaluate_reviewed_pool,
    export_review_assignments,
    merge_review_judgments,
)
from semantic_index import (
    DEFAULT_MODEL_PATH,
    SemanticPaperIndex,
    build_semantic_index,
)
from system_evaluation import evaluate_researchkg, render_evaluation_markdown
from zszwx_crawler import CrawlConfig, crawl_zszwx


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="researchkg", description="Build paper provenance profiles and lineage graphs.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    profile_parser = subparsers.add_parser("profile-papers", help="Extract paper profiles.")
    profile_parser.add_argument("--papers", required=True, type=Path)
    profile_parser.add_argument("--output", required=True, type=Path)
    profile_parser.add_argument("--dimensions", type=Path)
    profile_parser.add_argument("--profile-mode", choices=["deterministic", "llm"], default="deterministic")
    _add_llm_args(profile_parser)

    graph_parser = subparsers.add_parser("build-graph", help="Build a lineage graph from paper profiles.")
    graph_parser.add_argument("--profiles", required=True, type=Path)
    graph_parser.add_argument("--output-root", required=True, type=Path)

    entity_graph_parser = subparsers.add_parser(
        "build-entity-graph", help="Build a queryable paper/author/institution/venue/topic graph."
    )
    entity_graph_parser.add_argument("--papers", required=True, type=Path)
    entity_graph_parser.add_argument("--output-root", required=True, type=Path)
    entity_graph_parser.add_argument(
        "--profiles", type=Path, help="Optional profiles; only non-unknown labels with confidence >= 0.5 are linked."
    )

    query_graph_parser = subparsers.add_parser("query-entity-graph", help="Search the local SQLite entity graph.")
    query_graph_parser.add_argument("--db", required=True, type=Path)
    query_graph_parser.add_argument("--query", required=True)
    query_graph_parser.add_argument("--limit", type=int, default=10)

    audit_graph_parser = subparsers.add_parser(
        "audit-entity-graph", help="Audit graph integrity, coverage, and weak connectivity."
    )
    audit_graph_parser.add_argument("--db", required=True, type=Path)
    audit_graph_parser.add_argument("--output", type=Path)

    related_papers_parser = subparsers.add_parser(
        "related-papers", help="Rank related papers with explainable metadata and lexical evidence."
    )
    related_papers_parser.add_argument("--db", required=True, type=Path)
    related_papers_parser.add_argument("--paper-id", required=True)
    related_papers_parser.add_argument("--limit", type=int, default=10)
    related_papers_parser.add_argument("--max-feature-degree", type=int, default=2000)
    related_papers_parser.add_argument("--no-text", action="store_true")
    related_papers_parser.add_argument("--semantic-model", type=Path)

    graph_citation_walk_parser = subparsers.add_parser(
        "walk-graph-citations",
        help="Walk from query/seed through graph retrieval and verified citation edges.",
    )
    graph_citation_walk_parser.add_argument("--db", required=True, type=Path)
    graph_citation_walk_parser.add_argument("--query", default="")
    graph_citation_walk_parser.add_argument("--paper-id", default="")
    graph_citation_walk_parser.add_argument("--seed-limit", type=int, default=3)
    graph_citation_walk_parser.add_argument("--graph-limit", type=int, default=6)
    graph_citation_walk_parser.add_argument("--citation-branching", type=int, default=4)
    graph_citation_walk_parser.add_argument(
        "--direction",
        choices=["ancestors", "descendants", "both"],
        default="both",
    )
    graph_citation_walk_parser.add_argument("--no-text", action="store_true")
    graph_citation_walk_parser.add_argument("--semantic-model", type=Path)
    graph_citation_walk_parser.add_argument("--output", type=Path)

    citation_lineage_parser = subparsers.add_parser(
        "trace-citation-lineage",
        help="Trace a paper's audited incoming or outgoing citation lineage for 1–3 layers.",
    )
    citation_lineage_parser.add_argument("--db", required=True, type=Path)
    citation_lineage_parser.add_argument("--paper-id", required=True)
    citation_lineage_parser.add_argument(
        "--direction",
        choices=["ancestors", "descendants", "both"],
        default="both",
    )
    citation_lineage_parser.add_argument("--depth", type=int, choices=[1, 2, 3], default=2)
    citation_lineage_parser.add_argument("--branching", type=int, default=8)
    citation_lineage_parser.add_argument("--max-nodes", type=int, default=80)
    citation_lineage_parser.add_argument("--output", type=Path)

    citation_audit_parser = subparsers.add_parser(
        "audit-citation-lineage",
        help="Report citation-only coverage, connectivity, resolution, and evidence quality.",
    )
    citation_audit_parser.add_argument("--db", required=True, type=Path)
    citation_audit_parser.add_argument("--top-limit", type=int, default=10)
    citation_audit_parser.add_argument("--output", type=Path)

    pagerank_parser = subparsers.add_parser(
        "build-citation-pagerank",
        help="Compute confidence-weighted PageRank over audited CITES edges.",
    )
    pagerank_parser.add_argument("--db", required=True, type=Path)
    pagerank_parser.add_argument("--damping", type=float, default=0.85)
    pagerank_parser.add_argument("--tolerance", type=float, default=1e-10)
    pagerank_parser.add_argument("--max-iterations", type=int, default=100)
    pagerank_parser.add_argument("--output", type=Path)
    pagerank_parser.add_argument("--apply", action="store_true")

    pagerank_status_parser = subparsers.add_parser(
        "citation-pagerank-status", help="Show citation PageRank coverage and top papers."
    )
    pagerank_status_parser.add_argument("--db", required=True, type=Path)
    pagerank_status_parser.add_argument("--output", type=Path)

    pagerank_sync_parser = subparsers.add_parser(
        "sync-citation-pagerank-neo4j",
        help="Synchronize citation PageRank paper properties to Neo4j.",
    )
    pagerank_sync_parser.add_argument("--db", required=True, type=Path)
    pagerank_sync_parser.add_argument("--neo4j-env", required=True, type=Path)
    pagerank_sync_parser.add_argument("--batch-size", type=int, default=500)
    pagerank_sync_parser.add_argument("--timeout-seconds", type=float, default=120.0)
    pagerank_sync_parser.add_argument("--apply", action="store_true")

    optimize_db_parser = subparsers.add_parser(
        "optimize-entity-db", help="Add composite indexes, search indexes, and SQLite statistics."
    )
    optimize_db_parser.add_argument("--db", required=True, type=Path)

    semantic_build_parser = subparsers.add_parser(
        "build-semantic-index",
        help="Plan or build a resumable title/abstract vector index in SQLite.",
    )
    semantic_build_parser.add_argument("--db", required=True, type=Path)
    semantic_build_parser.add_argument("--model", type=Path, default=DEFAULT_MODEL_PATH)
    semantic_build_parser.add_argument("--batch-size", type=int, default=64)
    semantic_build_parser.add_argument("--max-length", type=int, default=192)
    semantic_build_parser.add_argument("--torch-threads", type=int, default=8)
    semantic_build_parser.add_argument("--limit", type=int, default=0)
    semantic_build_parser.add_argument("--force", action="store_true")
    semantic_build_parser.add_argument(
        "--apply", action="store_true", help="Write embeddings; otherwise only report pending work."
    )

    semantic_search_parser = subparsers.add_parser(
        "semantic-search", help="Search papers using the configured local vector model."
    )
    semantic_search_parser.add_argument("--db", required=True, type=Path)
    semantic_search_parser.add_argument("--query", required=True)
    semantic_search_parser.add_argument("--model", type=Path, default=DEFAULT_MODEL_PATH)
    semantic_search_parser.add_argument("--limit", type=int, default=10)

    retrieval_pool_parser = subparsers.add_parser(
        "build-retrieval-review-pool",
        help="Pool auditable vector/full-text/concept candidates for manual relevance review.",
    )
    retrieval_pool_parser.add_argument("--db", required=True, type=Path)
    retrieval_pool_parser.add_argument("--topics", required=True, type=Path)
    retrieval_pool_parser.add_argument("--model", type=Path, default=DEFAULT_MODEL_PATH)
    retrieval_pool_parser.add_argument("--per-channel-limit", type=int, default=10)
    retrieval_pool_parser.add_argument("--minimum-candidates", type=int, default=20)
    retrieval_pool_parser.add_argument("--max-channel-limit", type=int, default=40)
    retrieval_pool_parser.add_argument("--output", required=True, type=Path)

    retrieval_export_parser = subparsers.add_parser(
        "export-retrieval-review-assignments",
        help="Split a retrieval review pool into topic-balanced reviewer CSV files.",
    )
    retrieval_export_parser.add_argument("--pool", required=True, type=Path)
    retrieval_export_parser.add_argument("--output-dir", required=True, type=Path)
    retrieval_export_parser.add_argument(
        "--reviewer",
        action="append",
        default=[],
        help="Reviewer name; repeat for each reviewer (defaults to four numbered members).",
    )

    retrieval_import_parser = subparsers.add_parser(
        "import-retrieval-judgments",
        help="Validate reviewer CSV files, merge judgments, and calculate review metrics.",
    )
    retrieval_import_parser.add_argument("--pool", required=True, type=Path)
    retrieval_import_parser.add_argument(
        "--review-csv", required=True, action="append", type=Path
    )
    retrieval_import_parser.add_argument("--output", required=True, type=Path)
    retrieval_import_parser.add_argument("--metrics-output", type=Path)
    retrieval_import_parser.add_argument("--k", type=int, default=10)

    dimension_parser = subparsers.add_parser(
        "enrich-dimensions",
        help="Extract evidence-backed field/method/school/industry/innovation labels incrementally.",
    )
    dimension_parser.add_argument("--db", required=True, type=Path)
    dimension_parser.add_argument("--paper-id", action="append", default=[])
    dimension_parser.add_argument("--limit", type=int, default=0)
    dimension_parser.add_argument("--output", type=Path)
    dimension_parser.add_argument("--apply", action="store_true")

    dimension_status_parser = subparsers.add_parser(
        "dimension-status", help="Show active multidimensional label coverage and latest run."
    )
    dimension_status_parser.add_argument("--db", required=True, type=Path)

    dimension_sync_parser = subparsers.add_parser(
        "sync-dimensions-neo4j", help="Synchronize generated dimension nodes and edges to Neo4j."
    )
    dimension_sync_parser.add_argument("--db", required=True, type=Path)
    dimension_sync_parser.add_argument("--neo4j-env", required=True, type=Path)
    dimension_sync_parser.add_argument("--batch-size", type=int, default=500)
    dimension_sync_parser.add_argument("--apply", action="store_true")

    evaluation_parser = subparsers.add_parser(
        "evaluate-system",
        help="Run operational quality gates and optional fixed-gold evaluation.",
    )
    evaluation_parser.add_argument("--db", required=True, type=Path)
    evaluation_parser.add_argument("--gold", type=Path)
    evaluation_parser.add_argument("--semantic-model", type=Path)
    evaluation_parser.add_argument("--retrieval-k", type=int, default=10)
    evaluation_parser.add_argument("--agent-depth", type=int, choices=[1, 2, 3], default=2)
    evaluation_parser.add_argument("--agent-branching", type=int, default=4)
    evaluation_parser.add_argument("--agent-max-nodes", type=int, default=25)
    evaluation_parser.add_argument(
        "--citation-coverage-gate",
        type=float,
        default=0.285,
        help="Operational citation-network coverage gate (default: 0.285).",
    )
    evaluation_parser.add_argument(
        "--citation-delivery-target",
        type=float,
        default=0.30,
        help="Original delivery KPI retained for gap reporting (default: 0.30).",
    )
    evaluation_parser.add_argument("--output", type=Path)
    evaluation_parser.add_argument("--markdown-output", type=Path)

    resolution_parser = subparsers.add_parser(
        "resolve-entity-candidates",
        help="Generate auditable author/institution duplicate candidates without destructive merging.",
    )
    resolution_parser.add_argument("--db", required=True, type=Path)
    resolution_parser.add_argument(
        "--entity-type",
        action="append",
        choices=["author", "institution"],
        default=[],
    )
    resolution_parser.add_argument("--min-score", type=float, default=0.55)
    resolution_parser.add_argument("--max-group-size", type=int, default=30)
    resolution_parser.add_argument("--apply", action="store_true")

    resolution_auto_parser = subparsers.add_parser(
        "auto-resolve-entities",
        help="Resolve all pending author/institution candidates with strong rules and conservative AI.",
    )
    resolution_auto_parser.add_argument("--db", required=True, type=Path)
    resolution_auto_parser.add_argument("--llm-env", required=True, type=Path)
    resolution_auto_parser.add_argument("--ai-min-score", type=float, default=0.7)
    resolution_auto_parser.add_argument("--min-ai-confidence", type=float, default=0.9)
    resolution_auto_parser.add_argument("--ai-batch-size", type=int, default=8)
    resolution_auto_parser.add_argument("--ai-votes", type=int, default=2)
    resolution_auto_parser.add_argument("--model-revision", default="")
    resolution_auto_parser.add_argument("--apply", action="store_true")

    resolution_status_parser = subparsers.add_parser(
        "entity-resolution-status", help="Show automatic identity outcomes and canonical-link status."
    )
    resolution_status_parser.add_argument("--db", required=True, type=Path)
    resolution_status_parser.add_argument("--limit", type=int, default=20)

    resolution_cluster_parser = subparsers.add_parser(
        "entity-resolution-cluster",
        help="Show the canonical entity, source records, and automatic resolution links.",
    )
    resolution_cluster_parser.add_argument("--db", required=True, type=Path)
    resolution_cluster_parser.add_argument("--entity-id", required=True)
    resolution_cluster_parser.add_argument("--member-limit", type=int, default=100)

    resolution_sync_parser = subparsers.add_parser(
        "sync-entity-resolution-neo4j",
        help="Mirror canonical identity properties to Neo4j without changing topology.",
    )
    resolution_sync_parser.add_argument("--db", required=True, type=Path)
    resolution_sync_parser.add_argument("--neo4j-env", required=True, type=Path)
    resolution_sync_parser.add_argument("--batch-size", type=int, default=500)
    resolution_sync_parser.add_argument("--apply", action="store_true")

    viewer_parser = subparsers.add_parser(
        "serve-graph", help="Start the read-only interactive graph viewer."
    )
    viewer_parser.add_argument("--db", required=True, type=Path)
    viewer_parser.add_argument("--host", default="127.0.0.1")
    viewer_parser.add_argument("--port", type=int, default=8899)
    viewer_parser.add_argument(
        "--semantic-model",
        type=Path,
        help="Local transformer model used by the prebuilt semantic index.",
    )
    viewer_parser.add_argument(
        "--neo4j-env",
        type=Path,
        help="Optional env file enabling live Neo4j status and search.",
    )
    viewer_parser.add_argument(
        "--llm-env",
        type=Path,
        help="Optional env file enabling evidence-constrained LLM answers in QA.",
    )
    viewer_parser.add_argument(
        "--allow-remote",
        action="store_true",
        help="Explicitly allow binding to a non-loopback address.",
    )

    extract_claims_parser = subparsers.add_parser(
        "extract-claims",
        help="Extract auditable claim sentences, time scopes, and evidence-quality proxies.",
    )
    extract_claims_parser.add_argument("--db", required=True, type=Path)
    extract_claims_parser.add_argument(
        "--limit", type=int, default=0, help="Maximum papers to process; zero means all papers."
    )
    extract_claims_parser.add_argument("--max-claims", type=int, default=3)
    extract_claims_parser.add_argument("--force", action="store_true")

    materialize_claims_parser = subparsers.add_parser(
        "materialize-claim-graph",
        help="Persist extracted viewpoints as first-class Claim nodes and auditable relations.",
    )
    materialize_claims_parser.add_argument("--db", required=True, type=Path)
    materialize_claims_parser.add_argument("--paper-id", action="append", default=[])
    materialize_claims_parser.add_argument("--limit", type=int, default=0)
    materialize_claims_parser.add_argument("--no-relations", action="store_true")
    materialize_claims_parser.add_argument("--no-prune", action="store_true")
    materialize_claims_parser.add_argument("--apply", action="store_true")

    claim_graph_status_parser = subparsers.add_parser(
        "claim-graph-status",
        help="Show persisted Claim node and relation counts.",
    )
    claim_graph_status_parser.add_argument("--db", required=True, type=Path)

    claim_graph_sync_parser = subparsers.add_parser(
        "sync-claim-graph-neo4j",
        help="Synchronize persisted Claim nodes and relations from SQLite to Neo4j.",
    )
    claim_graph_sync_parser.add_argument("--db", required=True, type=Path)
    claim_graph_sync_parser.add_argument("--neo4j-env", required=True, type=Path)
    claim_graph_sync_parser.add_argument("--batch-size", type=int, default=500)
    claim_graph_sync_parser.add_argument("--timeout-seconds", type=float, default=30.0)
    claim_graph_sync_parser.add_argument("--apply", action="store_true")

    score_claims_parser = subparsers.add_parser(
        "score-claim-relations",
        help="Score related-paper claim pairs with a signed bidirectional NLI formula in [-1, 1].",
    )
    score_claims_parser.add_argument("--db", required=True, type=Path)
    score_claims_parser.add_argument(
        "--paper-id",
        action="append",
        default=[],
        help="Seed paper node ID; repeat for multiple papers. Defaults to extracted papers in ID order.",
    )
    score_claims_parser.add_argument("--paper-limit", type=int, default=20)
    score_claims_parser.add_argument(
        "--seed-offset", type=int, default=0, help="Skip this many deterministic seed papers."
    )
    score_claims_parser.add_argument("--candidate-limit", type=int, default=3)
    score_claims_parser.add_argument("--pair-limit", type=int, default=50)
    score_claims_parser.add_argument("--no-text", action="store_true")
    score_claims_parser.add_argument("--comparability-threshold", type=float, default=0.45)
    score_claims_parser.add_argument("--min-lexical-overlap", type=float, default=0.15)
    score_claims_parser.add_argument(
        "--candidate-min-overlap",
        type=float,
        default=0.08,
        help="Minimum concept overlap before running NLI on a paper pair.",
    )
    score_claims_parser.add_argument(
        "--claim-candidate-limit",
        type=int,
        default=60,
        help="Per-seed candidates retrieved directly from extracted claim text; zero disables it.",
    )
    score_claims_parser.add_argument(
        "--no-proposition-prefilter",
        action="store_true",
        help="Audit mode: allow weakly aligned candidates to reach NLI scoring.",
    )
    score_claims_parser.add_argument("--model", default=DEFAULT_NLI_MODEL)
    score_claims_parser.add_argument("--revision", default=None)
    score_claims_parser.add_argument("--device", default="cpu")
    score_claims_parser.add_argument("--batch-size", type=int, default=16)
    score_claims_parser.add_argument("--torch-threads", type=int, default=8)
    score_claims_parser.add_argument("--cache-dir", type=Path)
    score_claims_parser.add_argument("--local-files-only", action="store_true")
    score_claims_parser.add_argument("--force", action="store_true")

    trace_parser = subparsers.add_parser(
        "trace-opinion",
        help="Run a bounded, evidence-preserving graph walk for a paper or core viewpoint.",
    )
    trace_parser.add_argument("--db", required=True, type=Path)
    trace_input = trace_parser.add_mutually_exclusive_group(required=True)
    trace_input.add_argument("--query", help="Core viewpoint or paper-title text.")
    trace_input.add_argument("--paper-id", help="Exact paper node ID.")
    trace_parser.add_argument("--depth", type=int, choices=[1, 2, 3], default=2)
    trace_parser.add_argument("--branching", type=int, default=4)
    trace_parser.add_argument("--max-nodes", type=int, default=25)
    trace_parser.add_argument("--claim-limit", type=int, default=2)
    trace_parser.add_argument("--max-context-chars", type=int, default=24000)
    trace_parser.add_argument("--min-path-score", type=float, default=0.05)
    trace_parser.add_argument(
        "--semantic-model",
        type=Path,
        help="Use the prebuilt semantic index in query seeding and graph walks.",
    )
    trace_parser.add_argument("--format", choices=["json", "markdown"], default="json")
    trace_parser.add_argument("--output", type=Path)

    review_parser = subparsers.add_parser(
        "review-opinion",
        help="Generate an evidence-cited literature review from a query or seed paper.",
    )
    review_parser.add_argument("--db", required=True, type=Path)
    review_input = review_parser.add_mutually_exclusive_group(required=True)
    review_input.add_argument("--query")
    review_input.add_argument("--paper-id")
    review_parser.add_argument("--depth", type=int, choices=[1, 2, 3], default=2)
    review_parser.add_argument("--branching", type=int, default=4)
    review_parser.add_argument("--max-nodes", type=int, default=25)
    review_parser.add_argument("--claim-limit", type=int, default=2)
    review_parser.add_argument("--max-context-chars", type=int, default=24000)
    review_parser.add_argument("--min-path-score", type=float, default=0.05)
    review_parser.add_argument("--semantic-model", type=Path)
    review_parser.add_argument("--mode", choices=["deterministic", "llm"], default="deterministic")
    review_parser.add_argument("--format", choices=["json", "markdown"], default="markdown")
    review_parser.add_argument("--output", type=Path)
    _add_llm_args(review_parser)

    ingest_parser = subparsers.add_parser(
        "ingest-paper",
        help="Plan or apply an insert-only single-paper graph update.",
    )
    ingest_parser.add_argument("--db", required=True, type=Path)
    ingest_parser.add_argument("--paper", required=True, type=Path)
    ingest_parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply the transaction; without this flag the command is a dry run.",
    )
    ingest_parser.add_argument("--output", type=Path, help="Optional JSON audit report.")
    ingest_parser.add_argument(
        "--neo4j-delta-root",
        type=Path,
        help="Write a reviewed Neo4j MERGE package after --apply.",
    )

    update_parser = subparsers.add_parser(
        "update-paper",
        help="Plan or apply replacement of one paper's derived graph state.",
    )
    update_parser.add_argument("--db", required=True, type=Path)
    update_parser.add_argument("--paper", required=True, type=Path)
    update_parser.add_argument("--apply", action="store_true")
    update_parser.add_argument("--output", type=Path)
    update_parser.add_argument("--neo4j-delta-root", type=Path)

    delete_parser = subparsers.add_parser(
        "delete-paper",
        help="Plan or apply a soft delete while preserving incoming citations.",
    )
    delete_parser.add_argument("--db", required=True, type=Path)
    delete_parser.add_argument("--paper-id", required=True)
    delete_parser.add_argument("--apply", action="store_true")
    delete_parser.add_argument(
        "--confirm-paper-id",
        help="Required for --apply and must exactly match --paper-id.",
    )
    delete_parser.add_argument("--output", type=Path)
    delete_parser.add_argument("--neo4j-delta-root", type=Path)

    history_parser = subparsers.add_parser(
        "paper-history",
        help="Read update/delete audit history for one paper.",
    )
    history_parser.add_argument("--db", required=True, type=Path)
    history_parser.add_argument("--paper-id", required=True)
    history_parser.add_argument("--limit", type=int, default=20)
    history_parser.add_argument("--include-snapshots", action="store_true")

    verify_delta_parser = subparsers.add_parser(
        "verify-neo4j-delta",
        help="Verify file presence and SHA-256 hashes in a Neo4j delta package.",
    )
    verify_delta_parser.add_argument("--delta-root", required=True, type=Path)

    attach_parser = subparsers.add_parser("attach-paper", help="Attach one or more new papers to an existing lineage graph.")
    attach_parser.add_argument("--paper", required=True, type=Path)
    attach_parser.add_argument("--graph-root", required=True, type=Path)
    attach_parser.add_argument("--dimensions", type=Path)
    attach_parser.add_argument("--profile-mode", choices=["deterministic", "llm"], default="deterministic")
    attach_parser.add_argument("--attach-mode", choices=["deterministic", "llm"], default="deterministic")
    attach_parser.add_argument("--candidate-limit", type=int, default=24)
    _add_llm_args(attach_parser)

    crawl_parser = subparsers.add_parser("crawl-zszwx", help="Collect public ZSZWX paper metadata incrementally.")
    crawl_parser.add_argument("--output", required=True, type=Path)
    crawl_parser.add_argument("--max-records", type=int, default=100)
    crawl_parser.add_argument("--page-size", type=int, default=10)
    crawl_parser.add_argument("--delay-seconds", type=float, default=1.5)
    crawl_parser.add_argument("--timeout-seconds", type=float, default=30.0)
    crawl_parser.add_argument("--max-retries", type=int, default=3)
    crawl_parser.add_argument("--query", default="")
    crawl_parser.add_argument("--start-year", default="")
    crawl_parser.add_argument("--end-year", default="")
    crawl_parser.add_argument("--user-agent", default="ResearchKGAcademicCrawler/0.1 (public-metadata research crawler)")
    crawl_parser.add_argument("--no-resume", action="store_true")

    reference_parser = subparsers.add_parser(
        "crawl-zszwx-references",
        help="Collect public ZSZWX reference lists incrementally.",
    )
    reference_parser.add_argument("--papers", required=True, type=Path)
    reference_parser.add_argument("--output", required=True, type=Path)
    reference_parser.add_argument("--max-papers", type=int, default=100)
    reference_parser.add_argument("--page-size", type=int, default=10)
    reference_parser.add_argument("--delay-seconds", type=float, default=1.2)
    reference_parser.add_argument("--timeout-seconds", type=float, default=30.0)
    reference_parser.add_argument("--max-retries", type=int, default=3)
    reference_parser.add_argument(
        "--failure-cooldown-seconds",
        type=float,
        default=21600.0,
        help="Skip a paper for this many seconds after an audited endpoint failure.",
    )
    reference_parser.add_argument("--user-agent", default="ResearchKGAcademicCrawler/0.2 (public-metadata research crawler)")
    reference_parser.add_argument("--no-resume", action="store_true")

    citation_parser = subparsers.add_parser(
        "enrich-citations",
        help="Resolve audited ZSZWX reference records into exact CITES edges.",
    )
    citation_parser.add_argument("--db", required=True, type=Path)
    citation_parser.add_argument("--references", required=True, type=Path)
    citation_parser.add_argument("--apply", action="store_true")
    citation_parser.add_argument(
        "--only-new",
        action="store_true",
        help="Skip source records whose canonical SHA-256 is already imported.",
    )
    citation_parser.add_argument("--output", type=Path)

    citation_sync_parser = subparsers.add_parser(
        "sync-citations-neo4j",
        help="Synchronize audited SQLite CITES edges to Neo4j.",
    )
    citation_sync_parser.add_argument("--db", required=True, type=Path)
    citation_sync_parser.add_argument("--neo4j-env", required=True, type=Path)
    citation_sync_parser.add_argument("--batch-size", type=int, default=200)
    citation_sync_parser.add_argument(
        "--source-id",
        action="append",
        default=[],
        help="Only synchronize this changed source paper; repeat as needed.",
    )
    citation_sync_parser.add_argument(
        "--source-report",
        action="append",
        default=[],
        type=Path,
        help="Read changed source IDs from an enrichment or reattachment JSON report.",
    )
    citation_sync_parser.add_argument(
        "--timeout-seconds",
        type=float,
        default=120.0,
        help="Per-request timeout; project-volume Neo4j may need more than 20 seconds.",
    )
    citation_sync_parser.add_argument("--apply", action="store_true")

    reattach_parser = subparsers.add_parser(
        "reattach-references",
        help="Rewire provisional referenced works to uniquely matching paper nodes.",
    )
    reattach_parser.add_argument("--db", required=True, type=Path)
    reattach_parser.add_argument(
        "--target-paper-id",
        action="append",
        help="Only attach to this paper ID; repeat to select multiple targets.",
    )
    reattach_parser.add_argument("--apply", action="store_true")
    reattach_parser.add_argument("--output", type=Path)

    pipeline_status_parser = subparsers.add_parser(
        "citation-pipeline-status",
        help="Report live reference collection, import, and citation-network progress.",
    )
    pipeline_status_parser.add_argument("--db", required=True, type=Path)
    pipeline_status_parser.add_argument("--references", required=True, type=Path)
    pipeline_status_parser.add_argument("--output", type=Path)

    coverage_forecast_parser = subparsers.add_parser(
        "citation-coverage-forecast",
        help="Forecast the 30%% verified citation-network target from finalized evaluations.",
    )
    coverage_forecast_parser.add_argument("--evaluation-dir", required=True, type=Path)
    coverage_forecast_parser.add_argument("--target", type=float, default=0.30)
    coverage_forecast_parser.add_argument("--recent-interval-limit", type=int, default=3)
    coverage_forecast_parser.add_argument("--output", type=Path)

    candidate_review_parser = subparsers.add_parser(
        "citation-candidate-review",
        help="Build a manual-review queue for unresolved near-title citation candidates.",
    )
    candidate_review_parser.add_argument("--db", required=True, type=Path)
    candidate_review_parser.add_argument("--limit", type=int, default=500)
    candidate_review_parser.add_argument("--scan-limit", type=int, default=0)
    candidate_review_parser.add_argument("--minimum-similarity", type=float, default=0.94)
    candidate_review_parser.add_argument("--output", type=Path)

    external_citation_parser = subparsers.add_parser(
        "align-external-citations",
        help="Generate review-only citation candidates from external scholarly metadata.",
    )
    external_citation_parser.add_argument("--db", required=True, type=Path)
    external_citation_parser.add_argument(
        "--provider", choices=["openalex"], default="openalex"
    )
    external_citation_parser.add_argument(
        "--api-key-env",
        default="OPENALEX_API_KEY",
        help="Environment variable containing the provider API key.",
    )
    external_citation_parser.add_argument(
        "--allow-anonymous",
        action="store_true",
        help=(
            "Explicitly allow the provider's unauthenticated public endpoint when "
            "the API-key environment variable is empty."
        ),
    )
    external_citation_parser.add_argument("--max-source-papers", type=int, default=25)
    external_citation_parser.add_argument("--search-results", type=int, default=10)
    external_citation_parser.add_argument("--include-connected-sources", action="store_true")
    external_citation_parser.add_argument("--minimum-source-score", type=float, default=0.92)
    external_citation_parser.add_argument("--minimum-source-margin", type=float, default=0.04)
    external_citation_parser.add_argument("--delay-seconds", type=float, default=0.15)
    external_citation_parser.add_argument("--timeout-seconds", type=float, default=30.0)
    external_citation_parser.add_argument("--max-retries", type=int, default=3)
    external_citation_parser.add_argument("--output", required=True, type=Path)

    jsonl_snapshot_parser = subparsers.add_parser(
        "snapshot-jsonl",
        help="Atomically snapshot complete UTF-8 JSONL records from an append-only file.",
    )
    jsonl_snapshot_parser.add_argument("--source", required=True, type=Path)
    jsonl_snapshot_parser.add_argument("--output", required=True, type=Path)
    jsonl_snapshot_parser.add_argument("--report", type=Path)
    jsonl_snapshot_parser.add_argument("--skip-invalid", action="store_true")
    jsonl_snapshot_parser.add_argument("--quarantine", type=Path)

    args = parser.parse_args(argv)
    if args.command == "profile-papers":
        dimensions = load_dimensions(args.dimensions)
        client = _llm_client_from_args(args) if args.profile_mode == "llm" else None
        profiles = []
        llm_records = []
        for paper in load_papers(args.papers):
            if client is None:
                profile = build_paper_profile(paper, dimensions=dimensions)
            else:
                profile, llm_record = build_paper_profile_with_llm(paper, dimensions=dimensions, client=client)
                llm_records.append(llm_record.to_record())
            profiles.append(profile.to_record())
        write_jsonl(args.output, profiles)
        if llm_records:
            write_jsonl(args.output.with_suffix(args.output.suffix + ".llm_records.jsonl"), llm_records)
        print(
            json.dumps(
                {"profiles": len(profiles), "output": str(args.output), "profile_mode": args.profile_mode},
                ensure_ascii=False,
            )
        )
        return 0

    if args.command == "build-graph":
        from lineage_graph import load_profiles

        profiles = load_profiles(args.profiles)
        nodes, edges = graph_from_profiles(profiles)
        summary = write_graph(args.output_root, nodes, edges)
        print(json.dumps({"output_root": str(args.output_root), **summary}, ensure_ascii=False))
        return 0

    if args.command == "attach-paper":
        profile_client = _llm_client_from_args(args) if args.profile_mode == "llm" else None
        attach_client = _llm_client_from_args(args) if args.attach_mode == "llm" else None
        reports = attach_papers(
            args.paper,
            graph_root=args.graph_root,
            dimensions_path=args.dimensions,
            profile_mode=args.profile_mode,
            attach_mode=args.attach_mode,
            profile_client=profile_client,
            attach_client=attach_client,
            candidate_limit=args.candidate_limit,
        )
        summary = {
            "attached": len(reports),
            "graph_root": str(args.graph_root),
            "profile_mode": args.profile_mode,
            "attach_mode": args.attach_mode,
        }
        write_json(args.graph_root / "attached" / "summary.json", summary)
        print(json.dumps(summary, ensure_ascii=False))
        return 0

    if args.command == "build-entity-graph":
        summary = build_entity_graph_from_jsonl(args.papers, args.output_root, args.profiles)
        print(json.dumps({"output_root": str(args.output_root), **summary}, ensure_ascii=False))
        return 0

    if args.command == "query-entity-graph":
        results = search_entity_graph(args.db, args.query, args.limit)
        print(json.dumps({"query": args.query, "matches": len(results), "results": results}, ensure_ascii=False, indent=2))
        return 0

    if args.command == "audit-entity-graph":
        report = audit_entity_graph(args.db)
        if args.output:
            write_json(args.output, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "related-papers":
        semantic_index = (
            SemanticPaperIndex(args.db, model_path=args.semantic_model)
            if args.semantic_model
            else None
        )
        results = hybrid_related_papers(
            args.db,
            args.paper_id,
            args.limit,
            max_feature_degree=args.max_feature_degree,
            include_text=not args.no_text,
            semantic_index=semantic_index,
        )
        print(
            json.dumps(
                {"paper_id": args.paper_id, "matches": len(results), "results": results},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.command == "walk-graph-citations":
        semantic_index = (
            SemanticPaperIndex(args.db, model_path=args.semantic_model)
            if args.semantic_model
            else None
        )
        report = graph_citation_walk(
            args.db,
            query=args.query,
            paper_id=args.paper_id,
            seed_limit=args.seed_limit,
            graph_limit=args.graph_limit,
            citation_branching=args.citation_branching,
            direction=args.direction,
            include_text=not args.no_text,
            semantic_index=semantic_index,
        )
        if args.output:
            write_json(args.output, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "trace-citation-lineage":
        report = trace_citation_lineage(
            args.db,
            args.paper_id,
            direction=args.direction,
            depth=args.depth,
            branching=args.branching,
            max_nodes=args.max_nodes,
        )
        if args.output:
            write_json(args.output, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "audit-citation-lineage":
        report = audit_citation_lineage(args.db, top_limit=args.top_limit)
        if args.output:
            write_json(args.output, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "build-citation-pagerank":
        report = build_citation_pagerank(
            args.db,
            damping=args.damping,
            tolerance=args.tolerance,
            max_iterations=args.max_iterations,
            apply=args.apply,
        )
        if args.output:
            write_json(args.output, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "citation-pagerank-status":
        report = citation_pagerank_status(args.db)
        if args.output:
            write_json(args.output, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "sync-citation-pagerank-neo4j":
        client = Neo4jHTTPClient.from_env_file(
            args.neo4j_env, timeout=args.timeout_seconds
        )
        report = sync_citation_pagerank_to_neo4j(
            args.db, client, batch_size=args.batch_size, apply=args.apply
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "optimize-entity-db":
        report = optimize_entity_database(args.db)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "extract-claims":
        report = extract_claims_to_database(
            args.db,
            limit=args.limit,
            max_claims=args.max_claims,
            force=args.force,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "materialize-claim-graph":
        report = materialize_claim_graph(
            args.db,
            paper_ids=args.paper_id,
            limit=args.limit,
            include_relations=not args.no_relations,
            prune_stale=not args.no_prune,
            apply=args.apply,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "claim-graph-status":
        print(json.dumps(claim_graph_status(args.db), ensure_ascii=False, indent=2))
        return 0

    if args.command == "sync-claim-graph-neo4j":
        client = Neo4jHTTPClient.from_env_file(
            args.neo4j_env, timeout=args.timeout_seconds
        )
        report = sync_claim_graph_to_neo4j(
            args.db, client, batch_size=args.batch_size, apply=args.apply
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "score-claim-relations":
        report = score_claim_relations(
            args.db,
            paper_ids=args.paper_id,
            paper_limit=args.paper_limit,
            seed_offset=args.seed_offset,
            candidate_limit=args.candidate_limit,
            pair_limit=args.pair_limit,
            include_text=not args.no_text,
            comparability_threshold=args.comparability_threshold,
            min_lexical_overlap=args.min_lexical_overlap,
            candidate_min_overlap=args.candidate_min_overlap,
            claim_candidate_limit=args.claim_candidate_limit,
            proposition_prefilter=not args.no_proposition_prefilter,
            model_name=args.model,
            revision=args.revision,
            device=args.device,
            batch_size=args.batch_size,
            torch_threads=args.torch_threads,
            cache_dir=args.cache_dir,
            local_files_only=args.local_files_only,
            force=args.force,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "build-semantic-index":
        report = build_semantic_index(
            args.db,
            model_path=args.model,
            apply=args.apply,
            batch_size=args.batch_size,
            max_length=args.max_length,
            limit=args.limit,
            force=args.force,
            torch_threads=args.torch_threads,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "semantic-search":
        index = SemanticPaperIndex(args.db, model_path=args.model)
        report = {
            "query": args.query,
            "results": index.search_query(args.query, limit=args.limit),
            "assertion_boundary": "retrieval_evidence_not_lineage",
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "build-retrieval-review-pool":
        report = build_retrieval_review_pool(
            args.db,
            args.topics,
            model_path=args.model,
            per_channel_limit=args.per_channel_limit,
            minimum_candidates=args.minimum_candidates,
            max_channel_limit=args.max_channel_limit,
            existing_pool_path=args.output if args.output.exists() else None,
        )
        write_json(args.output, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "export-retrieval-review-assignments":
        reviewers = args.reviewer or ["组员1", "组员2", "组员3", "组员4"]
        report = export_review_assignments(
            args.pool,
            args.output_dir,
            reviewer_ids=reviewers,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "import-retrieval-judgments":
        reviewed_pool, import_report = merge_review_judgments(
            args.pool,
            args.review_csv,
        )
        metrics = evaluate_reviewed_pool(reviewed_pool, k=args.k)
        write_json(args.output, reviewed_pool)
        if args.metrics_output:
            write_json(args.metrics_output, metrics)
        print(
            json.dumps(
                {"import": import_report, "metrics": metrics},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.command == "enrich-dimensions":
        report = enrich_paper_dimensions(
            args.db,
            paper_ids=args.paper_id,
            limit=args.limit,
            apply=args.apply,
        )
        if args.output:
            write_json(args.output, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "dimension-status":
        print(json.dumps(dimension_enrichment_status(args.db), ensure_ascii=False, indent=2))
        return 0

    if args.command == "sync-dimensions-neo4j":
        client = Neo4jHTTPClient.from_env_file(args.neo4j_env)
        report = sync_dimensions_to_neo4j(
            args.db,
            client,
            batch_size=args.batch_size,
            apply=args.apply,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "evaluate-system":
        report = evaluate_researchkg(
            args.db,
            gold_path=args.gold,
            semantic_model_path=args.semantic_model,
            retrieval_k=args.retrieval_k,
            agent_depth=args.agent_depth,
            agent_branching=args.agent_branching,
            agent_max_nodes=args.agent_max_nodes,
            citation_coverage_gate=args.citation_coverage_gate,
            citation_delivery_target=args.citation_delivery_target,
        )
        if args.output:
            write_json(args.output, report)
        if args.markdown_output:
            args.markdown_output.parent.mkdir(parents=True, exist_ok=True)
            args.markdown_output.write_text(render_evaluation_markdown(report), encoding="utf-8")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "resolve-entity-candidates":
        report = generate_entity_resolution_candidates(
            args.db,
            entity_types=tuple(args.entity_type or ["author", "institution"]),
            min_score=args.min_score,
            max_group_size=args.max_group_size,
            apply=args.apply,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "auto-resolve-entities":
        report = resolve_entities_automatically(
            args.db,
            llm_client=load_json_llm_client(args.llm_env) if args.apply else None,
            ai_min_score=args.ai_min_score,
            min_ai_confidence=args.min_ai_confidence,
            ai_batch_size=args.ai_batch_size,
            ai_votes=args.ai_votes,
            model_revision=args.model_revision,
            apply=args.apply,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "entity-resolution-status":
        print(
            json.dumps(
                entity_resolution_status(args.db, limit=args.limit),
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.command == "entity-resolution-cluster":
        print(
            json.dumps(
                entity_resolution_cluster_detail(
                    args.db,
                    args.entity_id,
                    member_limit=args.member_limit,
                ),
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.command == "sync-entity-resolution-neo4j":
        client = Neo4jHTTPClient.from_env_file(args.neo4j_env)
        report = sync_entity_resolution_to_neo4j(
            args.db,
            client,
            batch_size=args.batch_size,
            apply=args.apply,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "trace-opinion":
        semantic_index = (
            SemanticPaperIndex(args.db, model_path=args.semantic_model)
            if args.semantic_model
            else None
        )
        report = trace_opinion(
            args.db,
            query=args.query,
            paper_id=args.paper_id,
            depth=args.depth,
            branching=args.branching,
            max_nodes=args.max_nodes,
            claim_limit=args.claim_limit,
            max_context_chars=args.max_context_chars,
            min_path_score=args.min_path_score,
            semantic_index=semantic_index,
        )
        if args.format == "markdown":
            rendered = render_trace_markdown(report)
        else:
            rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered, encoding="utf-8")
            print(
                json.dumps(
                    {"output": str(args.output), **report["summary"]}, ensure_ascii=False
                )
            )
        else:
            print(rendered, end="")
        return 0

    if args.command == "review-opinion":
        semantic_index = (
            SemanticPaperIndex(args.db, model_path=args.semantic_model)
            if args.semantic_model
            else None
        )
        llm_client = _llm_client_from_args(args) if args.mode == "llm" else None
        report = generate_literature_review(
            args.db,
            query=args.query,
            paper_id=args.paper_id,
            depth=args.depth,
            branching=args.branching,
            max_nodes=args.max_nodes,
            claim_limit=args.claim_limit,
            max_context_chars=args.max_context_chars,
            min_path_score=args.min_path_score,
            semantic_index=semantic_index,
            llm_client=llm_client,
        )
        rendered = (
            render_literature_review_markdown(report)
            if args.format == "markdown"
            else json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        )
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered, encoding="utf-8")
            print(
                json.dumps(
                    {
                        "output": str(args.output),
                        "mode": report["mode"],
                        **report["trace_summary"],
                    },
                    ensure_ascii=False,
                )
            )
        else:
            print(rendered, end="")
        return 0

    if args.command == "ingest-paper":
        report = ingest_paper(
            args.db,
            load_single_paper(args.paper),
            apply=args.apply,
            neo4j_delta_root=args.neo4j_delta_root,
        )
        if args.output:
            write_json(args.output, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "update-paper":
        report = update_paper(
            args.db,
            load_single_paper(args.paper),
            apply=args.apply,
            neo4j_delta_root=args.neo4j_delta_root,
        )
        if args.output:
            write_json(args.output, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "delete-paper":
        report = delete_paper(
            args.db,
            args.paper_id,
            apply=args.apply,
            confirmation=args.confirm_paper_id,
            neo4j_delta_root=args.neo4j_delta_root,
        )
        if args.output:
            write_json(args.output, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "paper-history":
        report = paper_history(
            args.db,
            args.paper_id,
            limit=args.limit,
            include_snapshots=args.include_snapshots,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "verify-neo4j-delta":
        report = verify_neo4j_delta(args.delta_root)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["valid"] else 1

    if args.command == "serve-graph":
        serve_graph_viewer(
            args.db,
            host=args.host,
            port=args.port,
            allow_remote=args.allow_remote,
            neo4j_env_path=args.neo4j_env,
            semantic_model_path=args.semantic_model,
            llm_env_path=args.llm_env,
        )
        return 0

    if args.command == "crawl-zszwx":
        summary = crawl_zszwx(
            CrawlConfig(
                output=args.output,
                max_records=args.max_records,
                page_size=args.page_size,
                delay_seconds=args.delay_seconds,
                timeout_seconds=args.timeout_seconds,
                max_retries=args.max_retries,
                query=args.query,
                start_year=args.start_year,
                end_year=args.end_year,
                user_agent=args.user_agent,
                resume=not args.no_resume,
            )
        )
        print(json.dumps(summary, ensure_ascii=False))
        return 0

    if args.command == "crawl-zszwx-references":
        summary = crawl_zszwx_references(
            CitationCrawlConfig(
                papers=args.papers,
                output=args.output,
                max_papers=args.max_papers,
                page_size=args.page_size,
                delay_seconds=args.delay_seconds,
                timeout_seconds=args.timeout_seconds,
                max_retries=args.max_retries,
                failure_cooldown_seconds=args.failure_cooldown_seconds,
                user_agent=args.user_agent,
                resume=not args.no_resume,
            )
        )
        print(json.dumps(summary, ensure_ascii=False))
        return 0

    if args.command == "enrich-citations":
        report = enrich_citations(
            args.db,
            args.references,
            apply=args.apply,
            only_new=args.only_new,
        )
        if args.output:
            write_json(args.output, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "sync-citations-neo4j":
        selected_source_ids = set(args.source_id)
        incremental_sync = bool(args.source_id or args.source_report)
        for report_path in args.source_report:
            report_payload = json.loads(report_path.read_text(encoding="utf-8"))
            for key in ("processed_source_paper_ids", "affected_source_paper_ids"):
                selected_source_ids.update(
                    str(value) for value in (report_payload.get(key) or []) if str(value)
                )
        client = Neo4jHTTPClient.from_env_file(
            args.neo4j_env, timeout=args.timeout_seconds
        )
        report = sync_citations_to_neo4j(
            args.db,
            client,
            batch_size=args.batch_size,
            apply=args.apply,
            source_paper_ids=sorted(selected_source_ids) if incremental_sync else None,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "reattach-references":
        report = reattach_provisional_references(
            args.db,
            target_paper_ids=args.target_paper_id,
            apply=args.apply,
        )
        if args.output:
            write_json(args.output, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "citation-pipeline-status":
        report = citation_pipeline_status(args.db, args.references)
        if args.output:
            write_json(args.output, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "citation-coverage-forecast":
        report = forecast_from_evaluation_directory(
            args.evaluation_dir,
            target=args.target,
            recent_interval_limit=args.recent_interval_limit,
        )
        if args.output:
            write_json(args.output, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "citation-candidate-review":
        report = audit_unresolved_citation_candidates(
            args.db,
            limit=args.limit,
            scan_limit=args.scan_limit,
            minimum_similarity=args.minimum_similarity,
        )
        if args.output:
            write_json(args.output, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "align-external-citations":
        api_key = os.environ.get(args.api_key_env, "").strip()
        if not api_key and not args.allow_anonymous:
            parser.error(
                f"Environment variable {args.api_key_env!r} is missing or empty; "
                "the key is intentionally not accepted as a command-line value. "
                "Use --allow-anonymous only for a rate-limited public pilot."
            )
        client = OpenAlexClient(
            OpenAlexConfig(
                api_key=api_key,
                allow_anonymous=args.allow_anonymous,
                timeout_seconds=args.timeout_seconds,
                delay_seconds=args.delay_seconds,
                max_retries=args.max_retries,
            )
        )
        report = align_external_citations(
            args.db,
            client=client,
            max_source_papers=args.max_source_papers,
            search_results=args.search_results,
            isolated_only=not args.include_connected_sources,
            minimum_source_score=args.minimum_source_score,
            minimum_source_margin=args.minimum_source_margin,
        )
        write_json(args.output, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.command == "snapshot-jsonl":
        report = snapshot_complete_jsonl(
            args.source,
            args.output,
            skip_invalid=args.skip_invalid,
            quarantine_path=args.quarantine,
        )
        if args.report:
            write_json(args.report, report)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    raise ValueError(f"Unknown command: {args.command}")


def _add_llm_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--llm-model", default="")
    parser.add_argument("--llm-base-url", default="https://api.openai.com/v1")
    parser.add_argument("--llm-api-key", default="")
    parser.add_argument("--llm-api-key-env", default="OPENAI_API_KEY")
    parser.add_argument("--llm-temperature", type=float, default=0.0)
    parser.add_argument("--llm-timeout-seconds", type=int, default=120)
    parser.add_argument("--llm-max-tokens", type=int, default=0)


def _llm_client_from_args(args: argparse.Namespace) -> OpenAICompatibleJSONClient:
    return OpenAICompatibleJSONClient(
        LLMConfig(
            model=args.llm_model,
            base_url=args.llm_base_url,
            api_key=args.llm_api_key,
            api_key_env=args.llm_api_key_env,
            temperature=args.llm_temperature,
            timeout_seconds=args.llm_timeout_seconds,
            max_tokens=args.llm_max_tokens,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
