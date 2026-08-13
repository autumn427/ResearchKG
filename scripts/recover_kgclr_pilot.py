from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ALLOWED_ENV = {
    "RESEARCHKG_LLM_API_KEY",
    "RESEARCHKG_LLM_BASE_URL",
    "RESEARCHKG_LLM_MODEL",
    "RESEARCHKG_GENERATOR_MODEL",
    "RESEARCHKG_REVIEWER_MODEL",
    "RESEARCHKG_EVALUATOR_MODEL",
}


def _read_allowed_environment(pid: int) -> dict[str, str]:
    process_root = Path("/proc") / str(pid)
    command = (process_root / "cmdline").read_bytes().replace(b"\0", b" ").decode(
        "utf-8", errors="replace"
    )
    if "run_kgclr_experiments.py" not in command or str(ROOT) not in command:
        raise RuntimeError("source PID is not the expected KGCLR experiment process")
    values: dict[str, str] = {}
    for item in (process_root / "environ").read_bytes().split(b"\0"):
        if b"=" not in item:
            continue
        raw_name, raw_value = item.split(b"=", 1)
        name = raw_name.decode("utf-8", errors="strict")
        if name in ALLOWED_ENV:
            values[name] = raw_value.decode("utf-8", errors="strict")
    for required in ("RESEARCHKG_LLM_API_KEY", "RESEARCHKG_LLM_BASE_URL"):
        if not values.get(required, "").strip():
            raise RuntimeError(f"source process is missing {required}")
    return values


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Recover a KGCLR pilot while keeping credentials in process environment only."
    )
    parser.add_argument("--source-pid", type=int, required=True)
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

    recovered = _read_allowed_environment(args.source_pid)
    child_env = os.environ.copy()
    child_env.update(recovered)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable,
        str(ROOT / "scripts" / "run_kgclr_experiments.py"),
        "--config",
        str(args.config),
        "--output-dir",
        str(args.output_dir),
    ]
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
    output = (completed.stdout or "") + ("\n" if completed.stdout and completed.stderr else "") + (
        completed.stderr or ""
    )
    for name, value in recovered.items():
        if value:
            output = output.replace(value, f"[REDACTED_{name}]")
    (args.output_dir / "recovery_launcher.log").write_text(output, encoding="utf-8")
    return int(completed.returncode)


if __name__ == "__main__":
    raise SystemExit(main())
