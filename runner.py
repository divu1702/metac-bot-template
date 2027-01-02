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
from typing import Any, Callable, Sequence

import requests
from forecasting_tools import MetaculusClient, MetaculusQuestion
from forecasting_tools.data_models.forecast_report import ForecastReport

import ledger as status
from bot_config import BotConfig, with_switches
from claude_bot import ClaudeForecastBot, check_ready_to_post
from claude_cli import ClaudeAuthError, ClaudeCli, ClaudeError, ClaudeUsageLimitError
from ledger import Entry, Ledger

logger = logging.getLogger("bot")


NO_TOKEN = "none"  # reads public questions without logging in; cannot post


class PostingClient(MetaculusClient):
    """
    Keeps a comment that could not be posted, so that it can be sent again. Prizes
    need a comment on every forecast, and the rules ask for one forecast per question,
    so the comment is retried but the forecast is never redone.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.unposted_comments: list[tuple[int, str]] = []

    def post_question_comment(  # type: ignore[override]
        self, post_id: int, comment_text: str
    ) -> None:
        try:
            super().post_question_comment(post_id, comment_text)
        except requests.RequestException as error:
            logger.warning(f"Comment on post {post_id}: {describe_error(error)}")
            self.unposted_comments.append((post_id, comment_text))

    def retry_comments(self, waits: Sequence[float]) -> None:
        for wait in waits:
            if not self.unposted_comments:
                return
            time.sleep(wait)
            waiting, self.unposted_comments = self.unposted_comments, []
            for post_id, comment_text in waiting:
                self.post_question_comment(post_id, comment_text)

    def count_own_comments(self, post_id: int, user_id: int) -> int:
        self._sleep_between_requests()
        # The site refuses this request unless it names an author.
        params: dict[str, Any] = {"post": post_id, "author": user_id}
        response = requests.get(
            f"{self.base_url}/comments/",
            params={**params, "is_private": "true", "limit": 100},
            **self._get_auth_headers(),  # type: ignore
            timeout=self.timeout,
        )
        response.raise_for_status()
        return sum(
            comment["author"]["id"] == user_id for comment in response.json()["results"]
        )

    def _get_auth_headers(self) -> dict[str, dict[str, str]]:
        headers = super()._get_auth_headers()
        if self.token == NO_TOKEN:
            del headers["headers"]["Authorization"]
        return headers


@dataclass(frozen=True)
class Task:
    question: MetaculusQuestion
    tournament: str


@dataclass(frozen=True)
class Plan:
    forecast_calls: int = 0  # 0 means skip this question
    reason: str = ""
    stop: bool = False  # True means the whole run ends here
    version_1: bool = False  # True means without the switches, which costs far less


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
            and (reforecast or not _is_answered(question, ledger))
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
    five_hour_used = (cli.quota.five_hour_used if cli.quota else None) or 0
    version_1 = five_hour_used >= limits.version_1_above_five_hour_use
    calls, reasons = config.forecast.calls, []
    if used >= limits.single_forecast_at:
        calls = 1
        reasons.append("quota is short, so 1 forecast call")
    if version_1 and config.switches.double_research:
        reasons.append("the five-hour limit is filling up, so lighter research")
    return Plan(calls, "; ".join(reasons), version_1=version_1)


class Runner:
    def __init__(
        self,
        config: BotConfig,
        client: PostingClient,
        cli: ClaudeCli,
        ledger: Ledger,
        *,
        publish: bool,
        details_folder: Path | None = None,
        comment_waits: Sequence[float] = (60, 240),
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self.client = client
        self.cli = cli
        self.ledger = ledger
        self.publish = publish
        self.details_folder = details_folder  # only ever set for the testing area
        self.comment_waits = comment_waits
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

            entry = self._handle(task, plan)
            self.ledger.add(entry)
            done.append(entry)
            logger.info(describe_entry(entry))
            if entry.status == status.UNFINISHED or entry.error == ClaudeAuthError.kind:
                logger.info("Stopping: Claude cannot take more calls right now.")
                break
        return done

    def _handle(self, task: Task, plan: Plan) -> Entry:
        question = task.question
        first_record = len(self.cli.records)
        quota_before = self.cli.quota
        start = self.clock()
        result, error_name = status.FAILED, ""
        try:
            self.bot.predictions_per_research_report = plan.forecast_calls
            self.bot.config = (
                with_switches(self.config, []) if plan.version_1 else self.config
            )
            report = asyncio.run(self.bot.forecast_question(question))
            self._save_details(question, report.explanation)
            self._raise_if_limit_was_hit(first_record)
            check_ready_to_post(
                question, report.prediction, report.explanation, self.config
            )
            result = self._post(question, report)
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
            searches=sum(record.searches for record in records),
            pages=sum(record.pages for record in records),
            seconds=round(self.clock() - start, 1),
            five_hour_before=before.five_hour_used if before else None,
            five_hour_after=after.five_hour_used if after else None,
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
        self.client.retry_comments(self.comment_waits)
        if self.client.unposted_comments:
            self.client.unposted_comments = []
            return status.COMMENT_MISSING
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


def read_back(
    client: PostingClient, questions: list[MetaculusQuestion], only_once: bool = True
) -> list[str]:
    """
    Asks Metaculus what this account has posted, and returns one line per answered
    question where every forecast does not have its own comment. With `only_once`, as
    the tournament rules ask, a second forecast is also reported.
    """
    user_id = client.get_current_user_id()
    answered = [question for question in questions if question.already_forecasted]
    per_post: dict[int | None, int] = {}
    for question in answered:
        # A page can hold several questions, and some of them may have closed since.
        group = question.api_json.get("group_of_questions") or {}
        on_page = group.get("questions") or [question.api_json["question"]]
        per_post[question.id_of_post] = sum(map(_count_forecasts, on_page))
    comments = {post: client.count_own_comments(post or 0, user_id) for post in per_post}
    problems = []
    for question in answered:
        forecasts = _count_forecasts(question.api_json["question"])
        post = question.id_of_post
        line = (
            f"Question {question.id_of_question}: {forecasts} forecasts, "
            f"{comments[post]} comments on its post"
        )
        logger.info(line)
        if (only_once and forecasts != 1) or comments[post] != per_post[post]:
            problems.append(line)
    logger.info(f"{len(answered)} of {len(questions)} open questions are answered.")
    return problems


def _count_forecasts(question_json: dict[str, Any]) -> int:
    return len((question_json.get("my_forecasts") or {}).get("history") or [])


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
        f"{entry.output_tokens} out, {entry.searches} searches, {entry.pages} pages read, "
        f"{entry.seconds:.0f}s"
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
    if cli.quota and cli.quota.five_hour_used is not None:
        line = f"Everyone's use of the five-hour limit: {cli.quota.five_hour_used:.0%}"
        if entries and entries[0].five_hour_before is not None:
            line += f", from {entries[0].five_hour_before:.0%} at the start"
        lines.append(line)
    return "\n".join(lines)


def _is_answered(question: MetaculusQuestion, ledger: Ledger) -> bool:
    # The ledger is a second check, in case the site's answer leaves forecasts out.
    return bool(question.already_forecasted) or ledger.was_posted(
        question.id_of_question or 0
    )


def _closing_time(question: MetaculusQuestion) -> float:
    return question.close_time.timestamp() if question.close_time else float("inf")


def _is_open(question: MetaculusQuestion, now: float) -> bool:
    return _closing_time(question) > now
