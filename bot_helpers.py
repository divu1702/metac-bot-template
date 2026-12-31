"""Start-up helpers: quiet logs and a clear message when something is not set up."""

from __future__ import annotations

import logging
import os
import shutil
import warnings

_PLACEHOLDERS = {"", "1234567890", "REPLACE_ME", "your-token-here"}


def silence_noisy_dependencies() -> None:
    """
    Call this before importing forecasting_tools. That library logs research,
    forecasts and error texts, which must never reach a public log, so it is
    silenced fully. The bot's own logger reports what happened instead.
    """
    warnings.filterwarnings("ignore", message=r".*does not support cost tracking.*")
    for name in ("forecasting_tools", "LiteLLM", "httpx"):
        library_logger = logging.getLogger(name)
        library_logger.setLevel(logging.CRITICAL + 1)
        library_logger.propagate = False
        library_logger.addHandler(logging.NullHandler())
    try:
        from streamlit.logger import set_log_level

        set_log_level("error")
    except ImportError:
        pass


def find_setup_problems(needs_claude: bool = True) -> list[str]:
    problems = []
    if os.getenv("METACULUS_TOKEN", "").strip() in _PLACEHOLDERS:
        problems.append(
            "METACULUS_TOKEN is not set. On GitHub, add it under Settings > Secrets "
            "and variables > Actions. In a Claude cloud session, where the real token "
            "is attached outside the session, set it to any other text."
        )
    if needs_claude and shutil.which("claude") is None:
        problems.append("The `claude` command is not installed.")
    if (
        needs_claude
        and os.getenv("GITHUB_ACTIONS") == "true"
        and not os.getenv("CLAUDE_CODE_OAUTH_TOKEN", "").strip()
    ):
        problems.append(
            "CLAUDE_CODE_OAUTH_TOKEN is not set. Create it with `claude setup-token` "
            "on a trusted computer, then add it under Settings > Secrets and "
            "variables > Actions."
        )
    return problems
