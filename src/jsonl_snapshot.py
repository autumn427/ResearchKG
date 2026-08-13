from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any


def snapshot_complete_jsonl(
    source_path: str | Path,
    output_path: str | Path,
    *,
    skip_invalid: bool = False,
    quarantine_path: str | Path | None = None,
) -> dict[str, Any]:
    """Snapshot only fully written UTF-8 JSONL records from an append-only file.

    A concurrent writer may be in the middle of one UTF-8 character or JSON
    record.  The snapshot stops before that record and atomically publishes the
    validated prefix, so downstream imports never observe a torn final line.
    """
    source = Path(source_path).resolve()
    output = Path(output_path).resolve()
    if not source.is_file():
        raise FileNotFoundError(source)
    if source == output:
        raise ValueError("source and output must be different files")
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(f".{output.name}.{os.getpid()}.tmp")
    records = 0
    written_bytes = 0
    skipped_incomplete_tail = False
    digest = hashlib.sha256()
    invalid_records: list[dict[str, Any]] = []
    quarantined_lines: list[bytes] = []
    try:
        with source.open("rb") as source_handle, temporary.open("wb") as output_handle:
            line_number = 0
            while True:
                raw_line = source_handle.readline()
                if not raw_line:
                    break
                line_number += 1
                if not raw_line.endswith(b"\n"):
                    skipped_incomplete_tail = True
                    break
                try:
                    decoded = raw_line.decode("utf-8")
                    value = json.loads(decoded)
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    detail = {
                        "line_number": line_number,
                        "bytes": len(raw_line),
                        "sha256": hashlib.sha256(raw_line).hexdigest(),
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                    if not skip_invalid:
                        raise ValueError(
                            f"Invalid complete JSONL record at line {line_number}: {exc}"
                        ) from exc
                    invalid_records.append(detail)
                    quarantined_lines.append(raw_line)
                    continue
                if not isinstance(value, dict):
                    raise ValueError(f"JSONL record {records + 1} is not an object")
                output_handle.write(raw_line)
                digest.update(raw_line)
                records += 1
                written_bytes += len(raw_line)
            output_handle.flush()
            os.fsync(output_handle.fileno())
        os.replace(temporary, output)
        verified_digest = hashlib.sha256()
        verified_records = 0
        with output.open("rb") as verification_handle:
            for raw_line in verification_handle:
                if not raw_line.endswith(b"\n"):
                    raise OSError("Published JSONL snapshot has an incomplete record")
                try:
                    value = json.loads(raw_line.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise OSError("Published JSONL snapshot failed UTF-8/JSON verification") from exc
                if not isinstance(value, dict):
                    raise OSError("Published JSONL snapshot contains a non-object record")
                verified_digest.update(raw_line)
                verified_records += 1
        if verified_records != records or verified_digest.hexdigest() != digest.hexdigest():
            raise OSError("Published JSONL snapshot checksum or record count changed")
        if quarantine_path is not None and quarantined_lines:
            quarantine = Path(quarantine_path).resolve()
            if quarantine in {source, output}:
                raise ValueError("quarantine must differ from source and output")
            quarantine.parent.mkdir(parents=True, exist_ok=True)
            quarantine_temporary = quarantine.with_name(
                f".{quarantine.name}.{os.getpid()}.tmp"
            )
            try:
                with quarantine_temporary.open("wb") as quarantine_handle:
                    for raw_line in quarantined_lines:
                        quarantine_handle.write(raw_line)
                    quarantine_handle.flush()
                    os.fsync(quarantine_handle.fileno())
                os.replace(quarantine_temporary, quarantine)
            finally:
                if quarantine_temporary.exists():
                    quarantine_temporary.unlink()
    finally:
        if temporary.exists():
            temporary.unlink()
    return {
        "schema_version": "researchkg.jsonl_snapshot.v1",
        "source": str(source),
        "output": str(output),
        "records": records,
        "bytes": written_bytes,
        "sha256": digest.hexdigest(),
        "verified": True,
        "invalid_records": invalid_records,
        "invalid_record_count": len(invalid_records),
        "quarantine": str(Path(quarantine_path).resolve())
        if quarantine_path is not None and invalid_records
        else None,
        "skipped_incomplete_tail": skipped_incomplete_tail,
    }
