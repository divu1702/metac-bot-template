"""
Decides which questions to forecast, keeps to the limits, and posts.

The log is public, so it only ever holds question IDs, status, usage and error types.
"""

from __future__ import annotations

import asyncio
import logging
import time
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import requests
from forecasting_tools import MetaculusClient, MetaculusQuestion
from forecasting_tools.data_models.forecast_report import ForecastReport

import ledger as status
from bot_config import BotConfig
from claude_bot import ClaudeForecastBot, check_ready_to_post
from claude_cli import ClaudeAuthError, ClaudeCli, ClaudeError, ClaudeUsageLimitError
from ledger import Entry, Ledger

logger = logging.getLogger("bot")


class CommentNotPosted(Exception):
    """The forecast is up but its comment is not. Prize rules need both."""


class PostingClient(MetaculusClient):
    def post_question_comment(self, *args: Any, **kwargs: Any) -> None:
        try:
            super().post_question_comment(*args, **kwargs)  # retries by itself
        except Exception as error:
            raise CommentNotPosted(describe_error(error)) from error


@dataclass(frozen=True)
class Task:
    question: MetaculusQuestion
    tournament: str


@dataclass(frozen=True)
class Plan:
    forecast_calls: int = 0  # 0 means skip this question
    reason: str = ""
    stop: bool = False  # True means the whole run ends here


def find_tasks(
    client: MetaculusClient,
    config: BotConfig,
    tournaments: list[str],
    ledger: Ledger,
    reforecast: bool = False,
) -> list[Task]:
    """Open questions without a forecast, in tournament order, closing soonest first."""
    now = time.time()
    tasks: list[Task] = []
    seen: set[int | None] = set()
    for name in tournaments:
        questions = client.get_all_open_questions_from_tournament(
            getattr(config.tournaments, name)
        )
        waiting = [
            question
            for question in questions
            if question.id_of_question not in seen
            and _is_open(question, now)
            and (
                reforecast
                or not question.already_forecasted
                or ledger.needs_comment(question.id_of_question or 0)
            )
        ]
        logger.info(f"{name}: {len(questions)} open, {len(waiting)} to do")
        waiting.sort(key=_closing_time)
        tasks += [Task(question, name) for question in waiting]
        seen |= {question.id_of_question for question in waiting}
    return tasks


def make_plan(
    task: Task, config: BotConfig, ledger: Ledger, cli: ClaudeCli, now: float
) -> Plan:
    """Applies every limit in bot_config.toml, in one place."""
    limits = config.limits
    if len(ledger.last_day(now)) >= limits.daily_questions:
        return Plan(stop=True, reason="the daily question cap is reached")
    if cli.quota is not None:
        if (cli.quota.weekly_used or 0) >= limits.stop_above_weekly_use:
            return Plan(stop=True, reason="the plan's weekly limit is nearly used up")
        if (cli.quota.five_hour_used or 0) >= limits.stop_above_five_hour_use:
            return Plan(stop=True, reason="the five-hour limit is nearly used up")
    used = ledger.bot_weekly_use(now) / limits.bot_weekly_share
    if used >= 1:
        return Plan(stop=True, reason="the bot's weekly share is used up")

    if ledger.failures(task.question.id_of_question or 0, now) >= (
        limits.attempts_per_question
    ):
        return Plan(reason="it already failed the most times allowed")
    if not _is_open(task.question, now):
        return Plan(reason="it has closed")
    if task.tournament == "minibench" and used >= limits.drop_minibench_at:
        return Plan(reason="quota is short, so MiniBench is skipped")
    if used >= limits.single_forecast_at:
        return Plan(forecast_calls=1, reason="quota is short, so 1 forecast call")
    return Plan(forecast_calls=config.forecast.calls)


class Runner:
    def __init__(
        self,
        config: BotConfig,
        client: MetaculusClient,
        cli: ClaudeCli,
        ledger: Ledger,
        *,
        publish: bool,
        details_folder: Path | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self.client = client
        self.cli = cli
        self.ledger = ledger
        self.publish = publish
        self.details_folder = details_folder  # only ever set for the testing area
        self.clock = clock
        self.bot = ClaudeForecastBot(cli, config, metaculus_client=client)

    def run(self, tasks: list[Task]) -> list[Entry]:
        if not tasks:
            return []
        start = self.clock()
        done: list[Entry] = []
        try:
            asyncio.run(self.cli.check_quota(self.config.models.probe))
        except ClaudeUsageLimitError:
            logger.info("Stopping: the plan's usage limit is reached.")
            return []
        for task in tasks:
            now = self.clock()
            if now - start > self.config.limits.max_run_minutes * 60:
                logger.info("Stopping: this run has used its time.")
                break
            plan = make_plan(task, self.config, self.ledger, self.cli, now)
            if plan.stop:
                logger.info(f"Stopping: {plan.reason}.")
                break
            name = f"Question {task.question.id_of_question}"
            if plan.reason:
                logger.info(f"{name}: {plan.reason}.")
            if plan.forecast_calls == 0:
                continue

            entry = self._handle(task, plan.forecast_calls)
            self.ledger.add(entry)
            done.append(entry)
            logger.info(describe_entry(entry))
            if entry.status == status.UNFINISHED or entry.error == ClaudeAuthError.kind:
                logger.info("Stopping: Claude cannot take more calls right now.")
                break
        return done

    def _handle(self, task: Task, forecast_calls: int) -> Entry:
        question = task.question
        first_record = len(self.cli.records)
        quota_before = self.cli.quota
        start = self.clock()
        result, error_name = status.FAILED, ""
        try:
            self.bot.predictions_per_research_report = forecast_calls
            report = asyncio.run(self.bot.forecast_question(question))
            self._save_details(question, report.explanation)
            self._raise_if_limit_was_hit(first_record)
            check_ready_to_post(
                question, report.prediction, report.explanation, self.config
            )
            result = self._post(question, report)
        except CommentNotPosted as error:
            result, error_name = status.COMMENT_MISSING, str(error)
        except Exception as error:
            self._save_details(question, "".join(traceback.format_exception(error)))
            error_name = self._name_failure(error, first_record)
            if error_name == ClaudeUsageLimitError.kind:
                result = status.UNFINISHED

        records = self.cli.records[first_record:]
        before, after = quota_before, self.cli.quota
        return Entry(
            time=start,
            question_id=question.id_of_question or 0,
            post_id=question.id_of_post or 0,
            question_type=type(question).__name__.removesuffix("Question").lower(),
            tournament=task.tournament,
            status=result,
            error=error_name,
            calls=len(records),
            input_tokens=sum(record.input_tokens for record in records),
            cached_tokens=sum(record.cached_tokens for record in records),
            output_tokens=sum(record.output_tokens for record in records),
            cost_usd=round(sum(record.cost_usd for record in records), 4),
            seconds=round(self.clock() - start, 1),
            weekly_before=before.weekly_used if before else None,
            weekly_after=after.weekly_used if after else None,
            weekly_resets_at=after.weekly_resets_at if after else None,
        )

    def _post(self, question: MetaculusQuestion, report: ForecastReport) -> str:
        if not self.publish:
            return status.DRY_RUN
        if not _is_open(question, self.clock()):
            raise QuestionClosed()
        asyncio.run(report.publish_report_to_metaculus(self.client))
        return status.POSTED

    def _raise_if_limit_was_hit(self, first_record: int) -> None:
        # Two good forecasts out of three would still make a report, but a question
        # the limit cut short counts as unfinished and is retried whole.
        for record in self.cli.records[first_record:]:
            if record.status == ClaudeUsageLimitError.kind:
                raise ClaudeUsageLimitError("the plan's usage limit is reached")

    def _name_failure(self, error: BaseException, first_record: int) -> str:
        # The library wraps errors in its own, so look at what the calls reported.
        kinds = {record.status for record in self.cli.records[first_record:]}
        for kind in (ClaudeUsageLimitError.kind, ClaudeAuthError.kind):
            if kind in kinds:
                return kind
        return describe_error(error)

    def _save_details(self, question: MetaculusQuestion, text: str) -> None:
        if self.details_folder is None:
            return
        self.details_folder.mkdir(parents=True, exist_ok=True)
        (self.details_folder / f"{question.id_of_question}.md").write_text(text)


class QuestionClosed(Exception):
    pass


def describe_error(error: BaseException) -> str:
    """Names an error without its message, which could contain a forecast."""
    if isinstance(error, ClaudeError):
        return error.kind
    if isinstance(error, requests.HTTPError) and error.response is not None:
        return f"HTTP {error.response.status_code}"
    inner = getattr(error, "exceptions", None) or [error.__cause__]
    names = sorted({describe_error(e) for e in inner if e is not None})
    return type(error).__name__ + (f"({', '.join(names)})" if names else "")


def describe_entry(entry: Entry) -> str:
    text = (
        f"Question {entry.question_id} ({entry.question_type}, {entry.tournament}): "
        f"{entry.status}, {entry.calls} calls, {entry.input_tokens} in, "
        f"{entry.output_tokens} out, {entry.seconds:.0f}s"
    )
    return f"{text}, error: {entry.error}" if entry.error else text


def summarise(entries: list[Entry], ledger: Ledger, cli: ClaudeCli) -> str:
    """The end-of-run summary, as Markdown. Safe for a public page."""
    lines = [
        "| Question | Type | Status | Calls | Tokens in | Tokens out | Est. $ | Error |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for e in entries:
        lines.append(
            f"| {e.question_id} | {e.question_type} | {e.status} | {e.calls} "
            f"| {e.input_tokens} | {e.output_tokens} | {e.cost_usd:.2f} | {e.error} |"
        )
    now = time.time()
    lines += ["", f"Questions in the last 24 hours: {len(ledger.last_day(now))}"]
    lines.append(f"Bot's use of the weekly limit: {ledger.bot_weekly_use(now):.0%}")
    if cli.quota and cli.quota.weekly_used is not None:
        lines.append(f"Everyone's use of the weekly limit: {cli.quota.weekly_used:.0%}")
    return "\n".join(lines)


def _closing_time(question: MetaculusQuestion) -> float:
    return question.close_time.timestamp() if question.close_time else float("inf")


def _is_open(question: MetaculusQuestion, now: float) -> bool:
    return _closing_time(question) > now
