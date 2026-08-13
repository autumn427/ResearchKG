from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path


def inspect(path: Path) -> dict:
    lines = path.read_text(encoding="utf-8").splitlines()
    records: list[tuple[int, dict]] = []
    invalid: list[dict] = []
    for line_number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            records.append((line_number, json.loads(line)))
        except json.JSONDecodeError as exc:
            invalid.append(
                {
                    "line": line_number,
                    "length": len(line),
                    "error": str(exc),
                    "prefix": line[:120],
                    "suffix": line[-120:],
                }
            )

    ids = [str(record.get("source_paper_id") or "") for _, record in records]
    duplicates = {key: value for key, value in Counter(ids).items() if key and value > 1}
    total_references = sum(
        len(record.get("references") or [])
        for _, record in records
        if isinstance(record.get("references"), list)
    )
    return {
        "path": str(path),
        "size_bytes": path.stat().st_size,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "physical_lines": len(lines),
        "valid_records": len(records),
        "unique_source_ids": len(set(ids) - {""}),
        "empty_source_ids": sum(not source_id for source_id in ids),
        "total_references": total_references,
        "invalid": invalid,
        "duplicate_source_ids": duplicates,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit crawled reference JSONL before graph enrichment.")
    parser.add_argument("path", type=Path)
    parser.add_argument(
        "--strict",
        action="store_true",
        help="return a non-zero status for invalid JSON, duplicate IDs, or missing source IDs",
    )
    args = parser.parse_args()
    result = inspect(args.path)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.strict and (
        result["invalid"]
        or result["duplicate_source_ids"]
        or result["empty_source_ids"]
    ):
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
