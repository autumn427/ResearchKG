from __future__ import annotations

import json

from citation_coverage import build_citation_coverage_forecast


def _evaluation(path, *, papers, sources, network, edges):
    path.write_text(
        json.dumps(
            {
                "operational_quality": {
                    "graph": {"papers": papers},
                    "citations": {
                        "source_records": sources,
                        "papers_in_network": network,
                        "citation_edges": edges,
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    return path


def test_coverage_forecast_uses_recent_weighted_marginal_gain(tmp_path):
    paths = [
        _evaluation(tmp_path / "one.json", papers=1000, sources=100, network=70, edges=80),
        _evaluation(tmp_path / "two.json", papers=1000, sources=200, network=100, edges=120),
        _evaluation(tmp_path / "three.json", papers=1000, sources=300, network=120, edges=150),
    ]

    report = build_citation_coverage_forecast(paths, target=0.30)

    assert report["available"] is True
    assert report["target_network_papers"] == 300
    assert report["remaining_network_papers"] == 180
    assert report["marginal_network_papers_per_source"] == 0.25
    assert report["estimated_additional_source_records"] == 720
    assert report["estimated_total_source_records_at_target"] == 1020
    assert report["target_reachable_with_current_corpus"] is False
    assert report["projected_network_papers_at_full_collection"] == 295
    assert report["projected_full_collection_coverage"] == 0.295
    assert report["confidence"] == "medium"


def test_coverage_forecast_reports_insufficient_history_and_achieved_target(tmp_path):
    only = _evaluation(
        tmp_path / "only.json", papers=100, sources=40, network=20, edges=25
    )
    insufficient = build_citation_coverage_forecast([only], target=0.30)
    assert insufficient["available"] is False
    assert "two increasing" in insufficient["reason"]

    achieved_path = _evaluation(
        tmp_path / "achieved.json", papers=100, sources=80, network=35, edges=40
    )
    achieved = build_citation_coverage_forecast([achieved_path], target=0.30)
    assert achieved["available"] is True
    assert achieved["estimated_additional_source_records"] == 0
    assert achieved["confidence"] == "observed"
