"""Summarize consented pilot observations locally. Keep the worksheet private."""

import argparse
import json
import os
from collections import Counter
from pathlib import Path
from statistics import median
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from browser_to_mcp.evaluation.service import read_json

Seconds = Annotated[float, Field(gt=0)]
Day = Annotated[int, Field(ge=1, le=14)]
Delay = Literal["none", "setup", "instructions", "browser", "verification", "other"]


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Newcomer(Closed):
    seconds: Seconds | None = None
    correct: bool | None = None
    helped: bool | None = None
    delay: Delay | None = None


class Comparison(Closed):
    catalog: Literal["books", "laptops", "clothing"] | None = None
    pages: int | None = Field(default=None, gt=0)
    rows: int | None = Field(default=None, ge=0)
    manual_first: bool | None = None
    manual_seconds: Seconds | None = None
    manual_errors: int | None = Field(default=None, ge=0)
    repeat_seconds: Seconds | None = None
    verified_same_task: bool | None = None
    repeat_correct: bool | None = None
    repeat_cost_microusd: int | None = Field(default=None, ge=0)

    @property
    def comparable(self):
        return (
            self.manual_first is True
            and self.verified_same_task is True
            and self.repeat_correct is True
            and self.catalog is not None
            and self.pages is not None
            and self.rows is not None
            and self.manual_seconds is not None
            and self.repeat_seconds is not None
        )


class FollowUp(Closed):
    days_observed: Day | None = None
    real_use_days: list[Day] | None = None

    @model_validator(mode="after")
    def observed_only(self):
        if self.real_use_days is not None and (
            not self.days_observed or any(day > self.days_observed for day in self.real_use_days)
        ):
            raise ValueError("Only count days already observed.")
        return self


class Participant(Closed):
    slot: Literal["A", "B", "C"]
    consent: bool
    installation_seconds: Seconds | None = None
    newcomer: Newcomer = Field(default_factory=Newcomer)
    comparison: Comparison = Field(default_factory=Comparison)
    follow_up: FollowUp = Field(default_factory=FollowUp)


class Worksheet(Closed):
    participants: list[Participant] = Field(max_length=3)

    @model_validator(mode="after")
    def consent_and_slots(self):
        if len({p.slot for p in self.participants}) != len(self.participants):
            raise ValueError("Use a separate slot for each person.")
        for person in self.participants:
            if not person.consent and person != Participant(slot=person.slot, consent=False):
                raise ValueError("Remove observations without consent.")
        return self


def _median(values):
    return median(values) if values else None


def summarize(sheet: Worksheet):
    people = [p for p in sheet.participants if p.consent]
    attempts = [p.newcomer for p in people if p.newcomer.correct is not None]
    correct = [a.seconds for a in attempts if a.correct and a.seconds is not None]
    pairs = [p.comparison for p in people if p.comparison.comparable]
    # Include unsuccessful repeat runs in the cost record, never in time savings.
    runs = [
        p.comparison
        for p in people
        if p.comparison.repeat_seconds is not None
        or p.comparison.repeat_cost_microusd is not None
        or p.comparison.repeat_correct is not None
    ]
    costs = [r.repeat_cost_microusd for r in runs if r.repeat_cost_microusd is not None]
    completed = [
        set(p.follow_up.real_use_days)
        for p in people
        if p.follow_up.days_observed == 14 and p.follow_up.real_use_days is not None
    ]
    repeated = sum(len(days) >= 3 for days in completed)
    return {
        "participants": len(people),
        "median_installation_seconds": _median(
            [p.installation_seconds for p in people if p.installation_seconds is not None]
        ),
        "newcomer": {
            "outcomes": len(attempts),
            "timed_correct": len(correct),
            "incorrect_or_stopped": sum(not a.correct for a in attempts),
            "correct_under_ten_minutes": sum(seconds < 600 for seconds in correct),
            "median_first_correct_seconds": _median(correct),
            "helped": sum(a.helped is True for a in attempts),
            "delays": Counter(a.delay for a in attempts if a.delay),
        },
        "comparison": {
            "repeat_runs": len(runs),
            "incorrect_or_stopped": sum(r.repeat_correct is False for r in runs),
            "verified_pairs": len(pairs),
            "median_manual_seconds": _median([p.manual_seconds for p in pairs]),
            "median_repeat_seconds": _median([p.repeat_seconds for p in pairs]),
            "median_seconds_saved": _median([p.manual_seconds - p.repeat_seconds for p in pairs]),
            "median_manual_errors": _median(
                [p.manual_errors for p in pairs if p.manual_errors is not None]
            ),
            "repeat_costs_unknown": len(runs) - len(costs),
            "total_repeat_cost_microusd": sum(costs) if costs and len(costs) == len(runs) else None,
        },
        "repeat_use": {
            "completed_windows": len(completed),
            "three_or_more_days": repeated,
            "target": "pending" if len(completed) < 3 else "met" if repeated >= 2 else "missed",
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="Private JSON worksheet. See docs/PILOT.md.")
    parser.add_argument("--template", action="store_true", help="Create a blank worksheet and exit")
    args = parser.parse_args()
    try:
        if args.template:
            sheet = Worksheet(participants=[Participant(slot="A", consent=False)])
            args.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(args.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(sheet.model_dump_json(indent=2) + "\n")
            return
        data = read_json(args.path)
        print(json.dumps(summarize(Worksheet.model_validate(data)), indent=2, allow_nan=False))
    except FileExistsError:
        parser.error("Choose a new file. Existing observations are never overwritten.")
    except OSError:
        parser.error("Check the private worksheet path and permissions.")
    except (ValueError, RecursionError):
        # A validation exception can echo raw participant data, including unexpected keys.
        parser.error("Check consent, distinct slots, field types and days against the template.")


if __name__ == "__main__":
    main()
