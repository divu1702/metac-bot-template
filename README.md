# Metaculus forecasting bot on a Claude plan

An autonomous bot for the [Metaculus FutureEval](https://www.metaculus.com/futureeval/participate/)
bot tournaments. All of its AI calls run through Claude Code on the owner's Claude
subscription. It uses no paid API key.

It is built from the official [template bot](https://github.com/Metaculus/metac-bot-template).
The plan is in [METACULUS_BOT_BRIEF.md](METACULUS_BOT_BRIEF.md), progress is in
[STATUS.md](STATUS.md), and the reasons for each choice are in [CHANGELOG.md](CHANGELOG.md).

## How it forecasts

1. **Research.** One Claude call searches the web and writes a brief: current status, base
   rates, key dates, exact resolution wording, uncertainties and sources. It gives no
   probability, and it is told not to use the Metaculus community prediction or other bots.
2. **Forecast.** Three separate Claude calls, with no tools, each read the question and the
   brief and return their reasoning and a forecast.
3. **Combine.** The `forecasting-tools` library combines the three: the median for yes/no,
   numeric and date questions, and the average for multiple choice.
4. **Guard.** Yes/no forecasts are kept between 2% and 98%, and every multiple-choice option
   gets at least 1%. Numeric and date forecasts must pass the library's own checks.
5. **Post.** The forecast goes up with a private comment that shows the brief and all the
   reasoning. An answer that breaks a rule is sent back once to be fixed. If it is still
   wrong, nothing is posted.

## Safety

- The model gets no shell, no files and no secrets, because questions and web pages are
  untrusted input.
- Logs are public, so they only show question IDs, status, usage and error types.
- There is no dry run on live tournament questions, so nobody can tune the bot on them.

## Limits

Every setting is in [bot_config.toml](bot_config.toml). Before each question the bot checks:

- how many questions it attempted in the last 24 hours
- how much of the plan's weekly limit it has used itself
- how full the plan's five-hour and weekly limits are, counting the owner's own use

When quota runs short it first drops MiniBench, then makes one forecast instead of three.
At a limit it stops cleanly, and the next run picks up what is still open. It never forecasts
the same tournament question twice. If a comment fails, only the comment is sent again.

## Files

| File | What it does |
|---|---|
| `main.py` | The command that runs the bot |
| `runner.py` | Picks questions, applies the limits, posts |
| `claude_bot.py` | The prompts, the answer formats and the checks |
| `claude_cli.py` | Runs one `claude -p` call safely |
| `page_reader.py` | Gives Claude the full text of a web page |
| `ledger.py` | Remembers what each question cost |
| `scripts/try_invented.py` | Tries the bot on made-up questions |
| `scripts/compare_versions.py` | Measures two versions against the community forecast |
| `tests/` | Tests with a fake `claude` command. No network, no quota |

`main_with_no_framework.py` and `integrations/` come from the template and are not used by
this bot, apart from the optional [bot-review](integrations/README.md#bot-review) scoring.

## Commands

```bash
uv sync
uv run python -m pytest tests -q                    # tests
uv run python scripts/try_invented.py               # made-up questions, uses quota
uv run python main.py --max-questions 3             # testing area, posts nothing
uv run python main.py --max-questions 3 --publish   # testing area, posts
uv run python main.py --read-back                   # counts what is really on Metaculus
```

The `[switches]` in the settings file turn parts of the bot on and off. In the testing area,
`--switches double_research` tries one without changing the live bot.

On GitHub, **Test Bot** runs the bot on the testing area when started by hand, then reads
back what was posted. **Compare versions**, also started by hand, compares two sets of
switches and posts nothing. **Forecast on new AI tournament questions** looks for live
questions every 20 minutes, currently in MiniBench only. All three need the `METACULUS_TOKEN` and
`CLAUDE_CODE_OAUTH_TOKEN` secrets.

**Timer** is what starts it every 20 minutes, because GitHub's own schedule was not reliable
enough. It needs an environment called `every-20-minutes` with a 20-minute wait timer (repo
Settings, Environments). Start it once by hand and it keeps itself going. To stop the bot,
disable both workflows in the Actions tab.
