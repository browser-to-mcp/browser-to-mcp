"""Fictional data only. A controlled run must never stand in for a person's observations."""

import json
import os
import runpy
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts" / "pilot_observations.py"
PILOT = runpy.run_path(str(SCRIPT))


def report(*participants):
    return PILOT["summarize"](PILOT["Worksheet"](participants=list(participants)))


def participant(slot="A", **answers):
    return {"slot": slot, "consent": True, **answers}


def test_empty_template_is_private_and_pending(tmp_path, monkeypatch, capsys):
    path = tmp_path / "reports" / "private.json"
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--template", str(path)])
    PILOT["main"]()
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0
    original = path.read_bytes()
    assert json.loads(original)["participants"][0]["consent"] is False
    with pytest.raises(SystemExit):
        PILOT["main"]()
    assert path.read_bytes() == original
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), str(path)])
    PILOT["main"]()
    summary = json.loads(capsys.readouterr().out)
    assert summary == report()
    assert summary["participants"] == 0
    assert summary["newcomer"]["median_first_correct_seconds"] is None
    assert summary["comparison"]["median_seconds_saved"] is None
    assert summary["comparison"]["total_repeat_cost_microusd"] is None
    assert summary["repeat_use"]["target"] == "pending"


def test_no_data_echo_on_invalid_input(tmp_path, monkeypatch, capsys):
    path = tmp_path / "worksheet.json"
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), str(path)])
    for text in (
        '{"participants":[{"slot":"A","consent":true,"name":"PRIVATE"}]}',
        '{"participants":["PRIVATE"],"participants":[]}',
        '{"participants":[],"PRIVATE":true}',
    ):
        path.write_text(text)
        with pytest.raises(SystemExit, match="2"):
            PILOT["main"]()
        output = capsys.readouterr()
        assert not output.out and "PRIVATE" not in output.err


@pytest.mark.parametrize(
    "people",
    [
        [participant(consent=False, installation_seconds=10)],
        [participant(), participant()],
        [participant(consent=1)],
        [participant("PRIVATE")],
        [participant(newcomer={"correct": True, "seconds": 0})],
        [participant(newcomer={"seconds": float("nan")})],
        [participant(comparison={"manual_seconds": True})],
        [participant(comparison={"repeat_cost_microusd": -1})],
        [participant(follow_up={"days_observed": 10, "real_use_days": [11]})],
        [participant(follow_up={"days_observed": 15})],
        [participant(follow_up={"days_observed": 14, "real_use_days": [0]})],
        [participant(follow_up={"days_observed": 14, "real_use_days": [True]})],
    ],
)
def test_only_consented_anonymous_valid_measurements(people):
    with pytest.raises(ValueError):
        report(*people)


def test_newcomer_timer_excludes_installation_and_keeps_failed_attempts():
    summary = report(
        participant(installation_seconds=900, newcomer={"seconds": 599.9, "correct": True}),
        participant("B", newcomer={"seconds": 600, "correct": True, "helped": True}),
        participant("C", newcomer={"seconds": 5, "correct": False, "delay": "browser"}),
    )
    assert summary["median_installation_seconds"] == 900
    assert summary["newcomer"] == {
        "outcomes": 3,
        "timed_correct": 2,
        "incorrect_or_stopped": 1,
        "correct_under_ten_minutes": 1,
        "median_first_correct_seconds": 599.95,
        "helped": 1,
        "delays": {"browser": 1},
    }


def test_keep_negative_savings_and_unknown_costs_on_failed_or_unmatched_runs():
    pair = {
        "catalog": "books",
        "pages": 1,
        "rows": 3,
        "manual_first": True,
        "manual_errors": 1,
        "manual_seconds": 20,
        "repeat_seconds": 25,
        "verified_same_task": True,
        "repeat_correct": True,
        "repeat_cost_microusd": 0,
    }
    for outcome in (False, None):
        failed = participant(comparison=pair | {"repeat_correct": outcome, "repeat_seconds": 1})
        rejected = report(failed)["comparison"]
        assert rejected["verified_pairs"] == 0 and rejected["median_seconds_saved"] is None
        assert rejected["incorrect_or_stopped"] == int(outcome is False)
    checked = participant(comparison=pair)
    assert report(checked)["comparison"]["total_repeat_cost_microusd"] == 0
    summary = report(
        checked,
        participant("B", comparison=pair | {"manual_first": False, "manual_seconds": 80}),
        participant(
            "C", comparison=pair | {"verified_same_task": False, "repeat_cost_microusd": None}
        ),
    )
    result = summary["comparison"]
    assert result["verified_pairs"] == 1 and result["repeat_runs"] == 3
    assert result["median_seconds_saved"] == -5
    assert result["repeat_costs_unknown"] == 1 and result["total_repeat_cost_microusd"] is None
    assert "books" not in json.dumps(summary) and "slot" not in json.dumps(summary)


def test_repeat_use_needs_three_full_windows_and_three_distinct_days():
    def follow(slot, days, observed=14):
        return participant(slot, follow_up={"days_observed": observed, "real_use_days": days})

    first = follow("A", [1, 2, 14])
    second = follow("B", [1, 2, 2])
    assert report(first, second)["repeat_use"]["target"] == "pending"
    for incomplete in (follow("C", [1, 2, 3], 13), follow("C", None)):
        assert report(first, second, incomplete)["repeat_use"]["target"] == "pending"
    assert report(first, second, follow("C", []))["repeat_use"]["target"] == "missed"
    assert report(first, second, follow("C", [1, 3, 8]))["repeat_use"] == {
        "completed_windows": 3,
        "three_or_more_days": 2,
        "target": "met",
    }
