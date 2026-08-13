from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from kgclr_experiments import build_plan, load_json, run_evidence_only, run_experiment
from llm_client import LLMConfig, OpenAICompatibleJSONClient


def _client(config: dict, *, role: str) -> OpenAICompatibleJSONClient:
    llm = dict(config.get("llm") or {})
    common_model_env = str(llm.get("model_env") or "RESEARCHKG_LLM_MODEL")
    role_model_env = str(llm.get(f"{role}_model_env") or "")
    configured_model = str(
        llm.get(f"{role}_model") or llm.get("model") or ""
    ).strip()
    model = (
        os.environ.get(role_model_env, "").strip() if role_model_env else ""
    ) or os.environ.get(common_model_env, "").strip() or configured_model
    base_url_env = str(llm.get("base_url_env") or "RESEARCHKG_LLM_BASE_URL")
    base_url = os.environ.get(base_url_env, "").strip()
    api_key_env = str(llm.get("api_key_env") or "RESEARCHKG_LLM_API_KEY")
    missing = []
    if not model:
        missing.append(
            f"{role_model_env} or {common_model_env}" if role_model_env else common_model_env
        )
    if not base_url:
        missing.append(base_url_env)
    if not os.environ.get(api_key_env, ""):
        missing.append(api_key_env)
    if missing:
        raise RuntimeError(
            "Missing required environment variables: "
            + ", ".join(missing)
            + ". Values are intentionally not accepted on the command line."
        )
    return OpenAICompatibleJSONClient(
        LLMConfig(
            model=model,
            base_url=base_url,
            api_key_env=api_key_env,
            api_mode=str(llm.get("api_mode") or "chat_completions"),
            json_mode=str(llm.get("json_mode") or "response_format"),
            temperature=float(llm.get("temperature") or 0.0),
            max_tokens=int(llm.get("max_tokens") or 0),
            timeout_seconds=int(llm.get("timeout_seconds") or 600),
            reasoning_effort=str(llm.get("reasoning_effort") or ""),
            reasoning_mode=str(llm.get("reasoning_mode") or ""),
            text_verbosity=str(llm.get("text_verbosity") or ""),
        )
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the KGCLR multi-topic baseline and ablation experiment.")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--plan", action="store_true", help="Print the run matrix and maximum API-call estimate.")
    parser.add_argument("--evidence-only", action="store_true", help="Freeze and validate evidence sets without calling an LLM.")
    parser.add_argument("--topic-limit", type=int, default=0)
    parser.add_argument("--groups", default="", help="Comma-separated group IDs.")
    parser.add_argument("--repetitions", type=int, default=0)
    parser.add_argument("--max-api-calls", type=int, default=0)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    config = load_json(args.config)
    config["_config_dir"] = str(args.config.resolve().parent)
    group_filter = {value.strip() for value in args.groups.split(",") if value.strip()} or None
    if args.plan:
        plan = build_plan(
            config,
            topic_limit=args.topic_limit,
            repetitions_override=args.repetitions,
            groups_filter=group_filter,
        )
        args.output_dir.mkdir(parents=True, exist_ok=True)
        plan_path = args.output_dir / "experiment_plan.json"
        plan_path.write_text(
            json.dumps(plan, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        print(f"Plan saved to {plan_path.resolve()}", file=sys.stderr)
        return 0
    if args.evidence_only:
        if group_filter or args.repetitions:
            raise ValueError("--groups and --repetitions do not affect --evidence-only")
        report = run_evidence_only(
            config,
            output_dir=args.output_dir,
            topic_limit=args.topic_limit,
        )
        print(
            json.dumps(
                {
                    "status": report["status"],
                    "topics": len(report["manifests"]),
                    "api_calls": 0,
                    "output": str((args.output_dir / "evidence_manifest.json").resolve()),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    generator = _client(config, role="generator")
    reviewer = _client(config, role="reviewer")
    evaluator = _client(config, role="evaluator")
    report = run_experiment(
        config,
        generator_client=generator,
        reviewer_client=reviewer,
        evaluator_client=evaluator,
        output_dir=args.output_dir,
        topic_limit=args.topic_limit,
        repetitions_override=args.repetitions,
        groups_filter=group_filter,
        max_api_calls_override=args.max_api_calls,
        force=args.force,
    )
    print(
        json.dumps(
            {
                "actual_api_calls": report["actual_api_calls"],
                "runs": len(report["records"]),
                "output": str((args.output_dir / "experiment_report.md").resolve()),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
