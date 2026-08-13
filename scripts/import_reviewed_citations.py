from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from reviewed_citation_import import import_reviewed_citations


parser = argparse.ArgumentParser()
parser.add_argument("--db", required=True, type=Path)
parser.add_argument("--review-report", required=True, type=Path)
parser.add_argument("--approvals", required=True, type=Path)
parser.add_argument("--apply", action="store_true")
parser.add_argument("--output", type=Path)
args = parser.parse_args()

report = import_reviewed_citations(
    args.db,
    review_report_path=args.review_report,
    approvals_path=args.approvals,
    apply=args.apply,
)
if args.output:
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(report, ensure_ascii=False, indent=2))
