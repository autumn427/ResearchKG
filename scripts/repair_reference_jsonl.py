#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path


def inspect_rows(path: Path) -> tuple[list[bytes], list[dict[str, object]]]:
    raw_rows = path.read_bytes().split(b"\n")
    valid: list[bytes] = []
    rejected: list[dict[str, object]] = []
    for line_number, raw_row in enumerate(raw_rows, start=1):
        if not raw_row:
            continue
        try:
            text = raw_row.decode("utf-8")
            value = json.loads(text)
            if not isinstance(value, dict) or not value.get("source_paper_id"):
                raise ValueError("record is not an object with source_paper_id")
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            rejected.append(
                {
                    "line_number": line_number,
                    "bytes": len(raw_row),
                    "sha256": hashlib.sha256(raw_row).hexdigest(),
                    "error": f"{type(exc).__name__}: {exc}",
                    "prefix_hex": raw_row[:64].hex(),
                }
            )
            continue
        valid.append(raw_row)
    return valid, rejected


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate a reference JSONL and optionally remove only invalid physical rows."
    )
    parser.add_argument("--path", required=True, type=Path)
    parser.add_argument("--backup-dir", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    path = args.path.resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    before_sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    valid, rejected = inspect_rows(path)
    report: dict[str, object] = {
        "schema_version": "researchkg.reference_jsonl_repair.v1",
        "path": str(path),
        "applied": args.apply,
        "valid_records": len(valid),
        "rejected_records": len(rejected),
        "rejected": rejected,
        "before_sha256": before_sha256,
        "backup": None,
        "after_sha256": before_sha256,
        "finished_at": datetime.now(timezone.utc).isoformat(),
    }
    if args.apply and rejected:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        args.backup_dir.mkdir(parents=True, exist_ok=True)
        backup = args.backup_dir / f"{path.name}.before_repair_{stamp}"
        shutil.copy2(path, backup)
        backup.with_suffix(backup.suffix + ".sha256").write_text(
            f"{before_sha256}  {backup.name}\n", encoding="utf-8"
        )
        temporary = path.with_suffix(path.suffix + f".repair-{os.getpid()}.tmp")
        with temporary.open("wb") as handle:
            for row in valid:
                handle.write(row + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        repaired, remaining = inspect_rows(path)
        if remaining or len(repaired) != len(valid):
            raise RuntimeError("post-repair validation failed")
        report["backup"] = str(backup)
        report["after_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
