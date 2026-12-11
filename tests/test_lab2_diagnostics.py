from __future__ import annotations

from school_lab.lab2_diagnostics import build_diagnostics


def test_diagnostics_cover_mandatory_cases() -> None:
    payload = build_diagnostics()
    cases = payload["cases"]

    assert isinstance(cases, dict)
    assert {"exact", "formatting", "rename", "independent", "template"} <= set(cases)
    assert cases["exact"]["score"] == 1
    assert cases["formatting"]["score"] == 1
    assert cases["rename"]["score"] is not None
    assert cases["rename"]["score"] < 0.5
    assert cases["independent"]["score"] is not None
    assert cases["independent"]["score"] < 0.5


def test_template_case_shows_effect_of_exclusion() -> None:
    cases = build_diagnostics()["cases"]

    template = cases["template"]
    assert template["score_with_template"] >= template["score_without_template"]
    assert template["score_without_template"] == 0


def test_diagnostics_cover_edge_and_provenance_checks() -> None:
    cases = build_diagnostics()["cases"]

    assert cases["empty"]["score"] is None
    assert cases["empty"]["status"] == "insufficient_data"
    assert cases["invalid_source"]["status"] == "invalid_source"
    assert cases["invalid_source"]["score"] is None
    assert cases["self_match"]["eligible"] is False
    assert cases["repeat_version"]["eligible"] is False
    assert cases["repeat_version"]["version_pairs"] == [["diag-base", "diag-repeat"]]
    assert cases["standard_solution"]["score"] == 1
    assert cases["operator_change"]["score"] is not None
