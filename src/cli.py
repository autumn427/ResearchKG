from __future__ import annotations

import argparse
import json
from pathlib import Path

from fileio import write_json, write_jsonl
from lineage_graph import graph_from_profiles, write_graph
from llm_client import LLMConfig, OpenAICompatibleJSONClient
from paper_attach import attach_papers
from paper_profile import build_paper_profile, load_papers
from paper_profile_llm import build_paper_profile_with_llm
from provenance_schema import load_dimensions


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

    attach_parser = subparsers.add_parser("attach-paper", help="Attach one or more new papers to an existing lineage graph.")
    attach_parser.add_argument("--paper", required=True, type=Path)
    attach_parser.add_argument("--graph-root", required=True, type=Path)
    attach_parser.add_argument("--dimensions", type=Path)
    attach_parser.add_argument("--profile-mode", choices=["deterministic", "llm"], default="deterministic")
    attach_parser.add_argument("--attach-mode", choices=["deterministic", "llm"], default="deterministic")
    attach_parser.add_argument("--candidate-limit", type=int, default=24)
    _add_llm_args(attach_parser)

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
