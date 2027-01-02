# Build brief: Metaculus forecasting bot on a Claude Pro plan

For Claude Code. Written 31 Dec 2026. Facts were checked on that date against the sources at the end. Items marked **[verify]** were not checked; confirm them before relying on them.

On 2 Jan 2027 the owner approved deeper research, which overrides this brief. See `CHANGELOG.md`.

## 1. Goal

Build an autonomous bot that forecasts Metaculus questions, using the owner's Claude Pro subscription for its AI calls instead of a paid API key.

It must be working before the Spring 2027 FutureEval Bot Tournament opens on **25 Jan 2027** (closes 1 May 2027, $50,000 pool). Before that, it practises in the bot testing area and then in MiniBench.

**Success for version 1**

- It posts a valid forecast and comment on every open question it attempts, with nobody involved.
- It never submits a malformed or made-up fallback forecast.
- It stays inside a set share of the owner's Claude quota.
- We can see how much quota each question uses.

A high rank is not a version 1 goal.

## 2. Working with the owner

- He does not write code. Explain steps in plain language and give exact commands or clicks.
- He is comfortable with finance and probability reasoning.
- He has git and GitHub, and Claude Code signed in on a Pro plan.
- **He works only from his phone.** See section 2a.
- **Run the project yourself.** Do all the design, code, tests, pull requests, merges to this repo and scheduling. Move from one phase to the next without asking once its "done when" test passes. If it fails, fix it before moving on.
- **Come to him only for:**
  1. Access: sign-ups, tokens, permissions, network settings and the participation form.
  2. Privacy: anything that would make his personal data, tokens or private content visible to others.
  3. Anything that costs money, or accepts terms in his name.
  4. A rule in section 3 that is unclear or seems to block the plan.
- Group these requests. For each one, give the exact taps, why it is needed, and what you will do meanwhile. Keep working on whatever is not blocked.
- After each phase, leave a plain-language summary of up to 10 lines in `STATUS.md`: what works, what failed, quota used and what is next. Report failures honestly, and never mark a phase done on fake or skipped tests.

## 2a. Phone-only setup

Development happens in Claude Code cloud sessions, opened from the **Code** tab of the Claude app. There is no local terminal, so read "local" elsewhere in this brief as "in the cloud session".

- **Repo:** he forks the template in his phone's browser. A fork of a public repo is public, so keep logs quiet, as section 7 says.
- **Network:** the environment needs `www.metaculus.com` added to its allowed domains at claude.ai/code. Changes apply to new sessions.
- **Metaculus token in cloud sessions:** he saves it as a *network secret* on the environment, for host `www.metaculus.com`, with header `Authorization` and prefix `Token` (not the default `Bearer`). It is then attached outside the session, so the code never sees it. The template insists on a `METACULUS_TOKEN` value; use a harmless placeholder here and confirm that the real header is applied.
- **GitHub secrets:** he adds them in the browser, under repo Settings > Secrets and variables > Actions. Use this instead of `gh secret set`.
- **Keep replies short**, and give one action at a time.
- Never run `claude setup-token` in a cloud session, because the token would be printed into the transcript.

**Where the finished bot runs: choose one**

| | A. GitHub Actions (preferred) | B. Claude Code scheduled task (fully phone-only) |
|---|---|---|
| Claude login | Needs `claude setup-token`, run once in a terminal on any trusted computer | Uses the plan directly, no token |
| Frequency | Every 20 minutes | Hourly at most, which still fits a 3-hour window |
| Quota when idle | None | Each check starts a Claude session, about 24 a day |
| Status | Established | Research preview, so it may change |

For B, the scheduled session does the research and forecasting itself, following a fixed prompt in the repo, and calls a script that validates and posts. Check that the 2%–98% guard and all of section 3 still hold. Its transcripts show live forecasts, so do not use them for tuning.

Phase 1 needs `claude -p`. Check first whether it works inside a cloud session **[verify]**. If not, test with the fake command there and do the real call in GitHub Actions.

## 3. Rules that must not be broken

Read the current rules on the Metaculus resources page before the first live run. If they differ from this list, the page wins.

1. **No human in the loop.** The bot forecasts and comments through the API by itself.
2. **No tuning on live questions.** Nobody may run the bot on an open or upcoming tournament question, look at the output, and change the bot because of it. This applies to you too: do not open live forecasts or reasoning and then adjust prompts or settings. Use the bot testing area for development, and resolved questions for improvement.
3. **Comment on every forecast.** Prize eligibility needs a comment showing the reasoning under each question.
4. **One prize-eligible bot per person.**
5. **Participation form.** Its first section must be submitted each season, before forecasts start.
6. **Winners must describe the bot or share its code**, and may be inspected. Keep the README accurate.

If a rule and a feature conflict, drop the feature and tell the owner.

## 4. Accounts and secrets

The owner does the sign-ups and handles every token himself. Guide him, but never ask him to paste a token into the chat, and never print, log or commit one.

| Step | Who | Detail |
|---|---|---|
| Metaculus account | Owner | Sign up on the website and complete any email or human check |
| Bot account | Owner | Settings > My Forecasting Bots > create a bot, then copy its token |
| Participation form | Owner | https://forms.gle/aQdYMq9Pisrf1v7d8 |
| Claude token | Owner | Route A only: run `claude setup-token` once on a trusted computer. It lasts one year |
| Store the secrets | Owner | From a phone, use GitHub in the browser (section 2a). On a computer, use the two commands below |

```bash
gh secret set METACULUS_TOKEN
gh secret set CLAUDE_CODE_OAUTH_TOKEN
```

For local runs, use a `.env` file that is git-ignored. Check that it is ignored before he fills it in.

## 5. Starting point

Use the official template: https://github.com/Metaculus/metac-bot-template (checked at commit `c560e5b`, 30 Dec 2026).

What it already does:

- `main.py` holds `SpringTemplateBot2027`, a subclass of `ForecastBot` from `forecasting-tools` 0.3.9. That library fetches questions, skips those already forecast, takes the median of several predictions, validates and posts.
- It handles binary, multiple choice, numeric, discrete, date and conditional questions.
- `CURRENT_AI_COMPETITION_ID` already points at Spring 2027 (project 33232), and `CURRENT_MINIBENCH_ID` is `"minibench"`.
- `--mode test_questions` targets the bot testing area. `--mode tournament` runs the main season, then MiniBench.
- `docs/agentic_bot_spec.md` gives Metaculus's own design advice. Read it.

What must change:

- **`check_environment()`** in `bot_helpers.py` exits unless an OpenRouter, OpenAI or Anthropic API key exists. Make it accept `CLAUDE_CODE_OAUTH_TOKEN`, or a local Claude login.
- **Hidden AI calls.** The template also uses a "summarizer" model and a "parser" model (`structure_output`, two validation samples). Set `enable_summarize_research=False` and replace the parser with structured output, so no call goes to another provider or wastes quota.
- **Publishing is on by default**, even in test mode. Add a `--dry-run` flag, and make dry run the default for local runs.
- **The Metaculus Cup workflow** is not needed. Remove its schedule.

## 6. Design for version 1

For each new question:

1. **Research (1 call).** Claude searches the web and returns a brief: current status, base rates, key dates, exact resolution wording, and sources. It gives no probability.
2. **Forecast (3 independent calls, no tools).** Each gets the question, the brief and today's date, and returns reasoning plus a structured forecast.
3. **Combine.** Take the median, using the library's own aggregation.
4. **Guard.** Clamp binary forecasts to 2%–98% at first. Give multiple-choice options a small floor, then renormalise. For numeric questions, use the library's distribution checks and prompt for wide tails.
5. **Validate and post** the forecast and its comment.

Do not show the bot the community prediction or other bots' forecasts.

Keep these in one config file: models, effort, number of forecast calls, clamp limits, daily question cap and tournament order.

### Calling Claude

Write one small wrapper, `claude_cli.py`, that runs `claude -p` as a subprocess. Checked against Claude Code 2.1.358:

```bash
claude -p \
  --model <model> --effort <level> \
  --output-format json --json-schema '<schema>' \
  --tools "WebSearch,WebFetch" --allowedTools "WebSearch,WebFetch" \
  --permission-prompts none \
  --safe-mode --strict-mcp-config --no-session-persistence
```

For forecast calls, use `--tools ""` and leave out `--allowedTools`. These flags come from the command's help text; the full command has not been run, so test it first.

- **Do not use `--bare`.** It ignores the subscription token and needs a paid API key.
- **Remove `ANTHROPIC_API_KEY`** (and `ANTHROPIC_AUTH_TOKEN`) from the subprocess environment. In `-p` mode either would take priority over the subscription.
- **Remove `METACULUS_TOKEN`** from it too. Question text and web pages are untrusted input, so the model must have no access to secrets, shell or files.
- Send the prompt through stdin and run in an empty temporary folder.
- Check `is_error` first, because `subtype` can say "success" on a failure. Then read `structured_output`, which can be missing.
- Set a timeout. Retry a transient error twice, with a wait between tries.
- Record `usage` and `total_cost_usd` for each call. The dollar figure is an estimate, useful only for comparing how heavy the calls are.

### Staying inside the quota

Pro has a five-hour limit and a weekly limit, both shared with the owner's own chats and Claude Code work.

- Expected load is about 55 questions a week: 300–400 over the main season, plus about 60 in each two-week MiniBench round. At 4 calls each, that is about 220 calls a week.
- Process the main season before MiniBench, and questions closing soonest first.
- Stop a run cleanly at the daily cap or on a usage-limit error. Post nothing for unfinished questions; the next run retries them if they are still open.
- If quota is short, reduce in this order: MiniBench questions, then forecast calls from 3 to 1. Never skip research.
- Do not turn on paid extra usage.

## 7. Running it

This section describes route A: GitHub Actions, based on `run_bot_on_tournament.yaml`. Section 2a covers route B.

- Questions open at random hours and stay open for about **3 hours**. Keep the 20-minute schedule and the existing concurrency group, which stops runs overlapping.
- Install a pinned version of `@anthropic-ai/claude-code`, and pass in only the two secrets.
- Before installing Claude Code, do a cheap check for unanswered questions and exit early if there are none.
- **Public or private repo:** a fork of the template is public. A separate private repo on GitHub's free plan has a monthly minutes allowance that a 20-minute schedule may exceed. Public repos do not have this limit, but their logs and code are visible to everyone. **[verify]** the current allowance, then follow the default in section 10.
- In a public repo, logs must not contain reasoning, forecasts or research. Log only the question ID, status, call count, usage and errors.
- Scheduled workflows can be delayed, or paused after long inactivity. **[verify]**
- Alert the owner when a run fails. GitHub's failure emails are enough at first.

## 8. Phases

**Phase 1: Claude wrapper (local)**
- Build `claude_cli.py` with tests that use a fake `claude` command: success, `is_error`, missing `structured_output`, timeout and usage limit.
- Make one real research call and one real forecast call on an invented question.
- *Done when:* both return valid structured data through the Pro login, with no API key set.

**Phase 2: Full pipeline (dry run)**
- Connect the wrapper to research and to every question type. Run it on the bot testing area with posting off, a few questions at a time.
- *Done when:* each question type available there gives a valid forecast, and the usage per question is reported.

**Phase 3: Post to the testing area**
- Post there, first locally and then from GitHub Actions.
- *Done when:* the owner can see forecasts and comments under the bot's account, and a second run handles already-answered questions correctly.

**Phase 4: MiniBench**
- Confirm that the participation form is submitted and re-read the rules. Then enable the schedule for MiniBench only.
- New rounds start every other Monday. **[verify]** the next date on the site.
- *Done when:* one full round has run without manual fixes. Report the share of questions answered, failures and quota used.

**Phase 5: Main season**
- Before 25 Jan, enable project 33232 ahead of MiniBench in the order, and set the daily cap from Phase 4 data.

## 9. Improving it later

- Judge changes only on **resolved** questions. The template's optional `bot-review` integration scores them.
- Rank depends on the sum of spot peer scores, and prize share on the square of that sum. Coverage and avoiding confident misses matter most at the start.
- Change one thing at a time and record why in `CHANGELOG.md`.
- Backtests on old questions can mislead, because the model or a web search may already know the answer.
- Early leaderboards are noisy. Do not redesign on a handful of results.

## 10. Default decisions

Use these without asking. Change one only when measured results support it, and record why in `CHANGELOG.md`. The owner can override any of them.

1. **Where it runs:** route A if the `CLAUDE_CODE_OAUTH_TOKEN` secret exists in GitHub by the end of Phase 3. Otherwise route B. Never run both at once.
2. **Repo:** the public fork, with quiet logs. If that would expose anything private, stop and raise it as a privacy matter.
3. **Model:** compare Sonnet and Opus on invented questions in Phase 2 for valid output and usage. Use the stronger one for forecasts if the expected week fits the quota cap, and the lighter one for research.
4. **Quota cap:** aim for no more than half of his weekly limit. If the limit cannot be read directly, start at 8 questions a day and ask him for the usage percentage shown in his settings after the first week.
5. **Forecast calls:** 3 per question, or 1 if quota is short.
6. **Clamp limits:** 2%-98% until at least 50 questions have resolved.

Going live in MiniBench and in the main season is approved, once the participation form is confirmed, the earlier phases have passed and the rules have been re-read.

## 11. Out of scope

- Paid APIs or any paid service, unless the owner approves it first.
- Prediction-market trading, or connecting to Polymarket or Kalshi.
- A dashboard, database or web interface.
- Any data from his employer.

Metaculus's donated AI credits are aimed at bots with a proven record, such as a top 5% MiniBench ranking. Treat them as something to apply for later.

## Sources

- Template: https://github.com/Metaculus/metac-bot-template
- Rules and resources: https://www.metaculus.com/notebooks/38928/futureeval-resources-page/
- Tournament rules: https://www.metaculus.com/notebooks/28751/futureeval-tournament-rules/
- Spring 2027 season: https://www.metaculus.com/tournament/spring-futureeval-2027/
- Scoring: https://www.metaculus.com/help/scores-faq/
- Claude Code in scripts: https://code.claude.com/docs/en/headless
- Cloud environments: https://code.claude.com/docs/en/cloud-environments
- Claude Code scheduled tasks: https://code.claude.com/docs/en/routines
- Claude Code tokens: https://code.claude.com/docs/en/authentication
- Plan usage: https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan
