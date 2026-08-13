from __future__ import annotations

import argparse
import getpass
import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _required_value(env_name: str, prompt: str, *, hidden: bool) -> str:
    value = os.environ.get(env_name, "").strip()
    if value:
        return value
    value = (getpass.getpass(prompt) if hidden else input(prompt)).strip()
    if not value:
        raise RuntimeError(f"{env_name} cannot be empty")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Securely launch the one-topic KGCLR pilot without persisting the API key."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=ROOT / "configs" / "kgclr_experiment_pilot_v1.json",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=ROOT / "outputs" / "kgclr_experiment_pilot_v1",
    )
    args = parser.parse_args()

    api_key = _required_value(
        "RESEARCHKG_LLM_API_KEY",
        "API key (input hidden; not saved): ",
        hidden=True,
    )
    base_url = _required_value(
        "RESEARCHKG_LLM_BASE_URL",
        "OpenAI-compatible API base URL (not saved): ",
        hidden=False,
    )
    child_env = os.environ.copy()
    child_env["RESEARCHKG_LLM_API_KEY"] = api_key
    child_env["RESEARCHKG_LLM_BASE_URL"] = base_url

    command = [
        sys.executable,
        str(ROOT / "scripts" / "run_kgclr_experiments.py"),
        "--config",
        str(args.config),
        "--output-dir",
        str(args.output_dir),
    ]
    args.output_dir.mkdir(parents=True, exist_ok=True)
    diagnostic_path = args.output_dir / "secure_launcher.log"
    try:
        completed = subprocess.run(
            command,
            cwd=ROOT,
            env=child_env,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        stdout = completed.stdout or ""
        stderr = completed.stderr or ""
        sanitized = (stdout + ("\n" if stdout and stderr else "") + stderr).replace(
            api_key, "[REDACTED_API_KEY]"
        ).replace(base_url, "[REDACTED_BASE_URL]")
        diagnostic_path.write_text(sanitized, encoding="utf-8")
        if stdout:
            print(stdout, end="")
        if stderr:
            print(stderr, end="", file=sys.stderr)
        print(f"Sanitized diagnostic log: {diagnostic_path}")
        return int(completed.returncode)
    finally:
        child_env.pop("RESEARCHKG_LLM_API_KEY", None)
        api_key = ""


if __name__ == "__main__":
    raise SystemExit(main())
