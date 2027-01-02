"""
Remembers what each question cost, so the bot can keep to its limits.

One JSON line per attempted question. It holds IDs, status and usage only, never
forecasts or reasoning, so it is safe to show in a public log.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, fields
from pathlib import Path

DAY = 24 * 60 * 60

POSTED = "posted"
DRY_RUN = "dry_run"
FAILED = "failed"
UNFINISHED = "unfinished"  # the plan's limit was reached part-way
COMMENT_MISSING = "comment_missing"  # forecast posted, comment refused every time


@dataclass(frozen=True)
class Entry:
    time: float
    question_id: int
    post_id: int
    question_type: str
    tournament: str
    status: str
    error: str = ""
    calls: int = 0
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0  # an estimate at API prices; the plan is not billed
    seconds: float = 0.0
    searches: int = 0
    pages: int = 0
    five_hour_before: float | None = None
    five_hour_after: float | None = None
    weekly_before: float | None = None
    weekly_after: float | None = None
    weekly_resets_at: float | None = None


class Ledger:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.entries = _read(path)

    def add(self, entry: Entry) -> None:
        self.entries.append(entry)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as file:
            file.write(json.dumps(asdict(entry)) + "\n")

    def last_day(self, now: float) -> list[Entry]:
        """Questions that used quota in the last 24 hours."""
        return [
            entry
            for entry in self.entries
            if now - entry.time < DAY and entry.output_tokens > 0
        ]

    def failures(self, question_id: int, now: float) -> int:
        return sum(
            entry.question_id == question_id and entry.status == FAILED
            for entry in self.entries
            if now - entry.time < DAY
        )

    def was_posted(self, question_id: int) -> bool:
        return any(
            entry.question_id == question_id
            and entry.status in (POSTED, COMMENT_MISSING)
            for entry in self.entries
        )

    def bot_weekly_use(self, now: float) -> float:
        """
        The part of the current weekly limit the bot has used, from 0 to 1. It is a
        slight overestimate, because it includes anything the owner did meanwhile.
        """
        return sum(
            max(0.0, entry.weekly_after - entry.weekly_before)
            for entry in self.entries
            if entry.weekly_before is not None
            and entry.weekly_after is not None
            and (entry.weekly_resets_at or 0) > now
        )


def _read(path: Path) -> list[Entry]:
    if not path.exists():
        return []
    known = {field.name for field in fields(Entry)}
    entries = []
    for line in path.read_text().splitlines():
        try:
            data = json.loads(line)
            entries.append(Entry(**{k: v for k, v in data.items() if k in known}))
        except (ValueError, TypeError, AttributeError):
            continue  # a cut-off line must not stop the bot
    return entries
