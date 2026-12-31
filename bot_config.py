"""Loads bot_config.toml, the one place where the bot's settings live."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

CONFIG_FILE = Path(__file__).parent / "bot_config.toml"


@dataclass(frozen=True)
class Models:
    research: str
    research_effort: str
    forecast: str
    forecast_effort: str
    probe: str


@dataclass(frozen=True)
class Forecast:
    calls: int
    binary_min: float
    binary_max: float
    option_floor: float


@dataclass(frozen=True)
class Limits:
    daily_questions: int
    attempts_per_question: int
    max_run_minutes: float
    research_timeout_seconds: float
    forecast_timeout_seconds: float
    bot_weekly_share: float
    stop_above_weekly_use: float
    stop_above_five_hour_use: float
    drop_minibench_at: float
    single_forecast_at: float


@dataclass(frozen=True)
class Tournaments:
    main: int | str
    minibench: int | str
    testing: int | str
    order: list[str]


@dataclass(frozen=True)
class BotConfig:
    models: Models
    forecast: Forecast
    limits: Limits
    tournaments: Tournaments


def load_config(path: Path = CONFIG_FILE) -> BotConfig:
    data = tomllib.loads(path.read_text())
    return BotConfig(
        models=Models(**data["models"]),
        forecast=Forecast(**data["forecast"]),
        limits=Limits(**data["limits"]),
        tournaments=Tournaments(**data["tournaments"]),
    )
