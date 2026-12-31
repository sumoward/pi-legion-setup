# Plan: move between all the agent accounts automatically

**This is a proposal. None of the automatic switching exists yet.** It needs Brian's decisions
at the end before any paid or cloud step is built.

## The goal

Start every job on the free local model. If it cannot do the job, move to the next account
that has free use or credit left. Use up what is already paid for before spending more. When
every account is empty, finish on the local model, which never runs out.

## What works today

| Piece | State |
|---|---|
| Ordered list of accounts (`config/provider-registry.json`) | Works. Prints the order; does not send work. |
| Rules, spending caps and terms checks (`swarm-history/cli_proxy.py`) | Works and is tested, but the queue does not use it. |
| Queue | Local model only. If the model is down, jobs wait. A failed job records which AI would be next, and why; nothing is sent there. |
| Kimi to local fallback inside Pi (`config/model-fallback.json`) | Falls back to Ollama, which is off while Basalt runs, so it has nothing to land on. |
| Remaining credit per account (`scripts/agents_panel.py`) | Reads a file someone fills in by hand. Missing figures show `unknown`. |

## The accounts

Checked on the Legion on 29 December 2026 with `provider_registry.py check --probe`. "Not
confirmed" means the app is installed but its login was not tested.

| Order | Account | Cost | State | How work can reach it |
|---|---|---|---|---|
| 1 | Basalt `qwen4` | Free, local | Ready | Directly |
| 2 | Ollama | Free, local | Off while Basalt runs | Directly, after switching |
| 3 | OpenCode free models | Free, cloud | Ready | Its own command |
| 4 | GitHub Copilot Free | Free, limited | Not confirmed | Its own command |
| 5 | Antigravity | Free, limited | Not confirmed | Its own `agy` command only |
| 6 | Devin | Plan or credits | Pull request reviews skipped: out of credits | Pull request |
| 7 | Claude Code | Plan | Not in the registry yet | Its own `claude` command only |
| 8 | Muse | Plan | Manual | Chat |
| 9 | Kimi API | Paid per use | Key present, spending blocked | API |
| 10 | Mistral, Gemini, OpenAI, Anthropic APIs | Paid per use | Off, not approved | API |

ChatGPT/Codex by subscription is blocked until its terms are checked.

## How it would choose

1. **Start local.** Always.
2. **Decide if the job may leave the laptop.** Each job says `private` or `cloud-ok`. If it
   says nothing, it is private and stays local, even if it fails.
3. **Move on only for a clear reason:** the tests failed twice, the judge rejected it, or the
   account is out of credit, rate-limited or down. Never because an answer "looked weak".
4. **Use free accounts, then credits that expire soonest,** then other paid-for plans.
5. **Pay per use last,** with a cap per job and per day, and only if the job allows it.
6. **Finish local.** If nothing else is left, the job waits or retries on the local model and
   says so. It never fails silently and never spends to avoid waiting.

An account that says "out of credit" is skipped until its reset time. One that is only
rate-limited is skipped for 30 minutes. Each move is written down: from, to, why and the cost.

The next agent gets the same branch, the plan, the test command and the failure. The local
tester and judge still check the result, whoever built it.

## Rules that must not bend

- **One account per provider.** Rotating several accounts at the same provider to get past its
  limits usually breaks its terms and can get them all closed. This plan moves between
  different providers.
- **Subscriptions only through their own app.** Claude and Antigravity logins must not be fed
  into other tools. See the [terms check](CLI-PROXY.md#terms-check-2026-12-21--read-before-enabling-any-lane),
  and check again before building: terms change.
- **Unknown credit is not free credit.** If the balance cannot be read, treat it as unknown.
- **Unknown price means no spending.**
- **Keys stay in environment variables.** Nobody merges, publishes or spends but Brian.

## Build it in small steps

| Step | What | Done when | Cost |
|---|---|---|---|
| 1 | Queue writes down who it *would* have moved to, and why | A week of failed jobs has sensible suggestions | $0 |
| 2 | Add `private` / `cloud-ok` to jobs; add Claude Code to the registry | A private job can never leave, proven by a test | $0 |
| 3 | Move real failures to one free account (OpenCode) | A job that failed locally is finished there and passes the local judge | $0 |
| 4 | Skip empty or rate-limited accounts until they reset | Fake "out of credit" replies walk the whole list and end local | $0 |
| 5 | Add plans you already pay for, one at a time | Each finishes one harmless job through its own app | Uses credits |
| 6 | Pay-per-use with caps, starting with Kimi | A fake $1 cap stops the next call before it is made | Real money |

Step 1 is worth doing alone: it shows whether switching would help before anything leaves the
laptop. Stop after any step that does not earn its keep.

## Other improvements worth considering

- **Run two jobs at once.** Basalt has four slots and the queue uses one. Measure first.
- **Harder tests for the local model.** Finished on 22 December but never merged. It still fits
  today's code and its tests pass. It would show which jobs are safe to leave to the free model.
- **A morning summary** listing what finished, what failed and what needs you.
- **Read balances automatically** where a provider offers an official way to.

## Decisions for Brian

1. May any code go to free cloud models? If so, which projects?
2. Which accounts have credits, and when do they expire?
3. What is the most to spend per day? The configured backstop is $5, with $1 per run.
4. Is Claude Code to be used by the queue, or kept for your own work?
