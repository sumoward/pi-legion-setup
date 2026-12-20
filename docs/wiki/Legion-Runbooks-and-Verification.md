# Legion Runbooks & Verification

This page documents merged GitHub `main`, not the exact checkout on the Legion. In Muse's shared AI Drive evidence report of **2026-12-20**, the Legion's WSL `main` contained local merge and follow-up commits that had not been pushed to GitHub. Check the Windows and WSL revisions against the expected GitHub revision before running an acceptance checklist.

## Verified on the Legion on 2026-12-20

- The Legion checkout passed **86/86 Python tests**, **23/23 Vitest tests**, **11/11 meeting-recorder tests** and TypeScript typechecking. Passing suites run on the Legion still count as mock or fixture evidence where they stub tools, endpoints or resource readings.
- A real Pi pane task ran in Herdr using `basalt/qwen4` at **$0**. Basalt was serving on loopback; Whisper was off, and Ollama and tmux were retained for rollback. This confirmed the deployed default, not a full backend-switch or reboot rehearsal.
- The **Prompt 7** Basalt trial passed its gate: median 175.95 vs. 66.68 tokens/sec on Ollama 9B (2.64×, using different models), 20/20 valid tool calls and a correct patch. It is not the formal **Prompt 8** run. Muse also records Herdr's Prompt 7B adoption.
- The **Prompt 11** read-only scheduler `status` command worked in WSL, reporting 11,176 MiB VRAM in use. WSL needs `/usr/lib/wsl/lib` on `PATH` so `nvidia-smi` resolves. This did not exercise mode switching or validate live dashboard output.

## Merged Changes and Acceptance Status

| Change | What's in GitHub main | What still needs live evidence |
|---|---|---|
| [Review fixes (#2)](https://github.com/sumoward/pi-legion-setup/pull/2) | Corrected the Basalt example model config and Herdr launcher argument handling, fixed meeting-recorder batch configuration and deduplication, and expanded CI to cover Prompt 4–6 suites. | The fixes have automated coverage; the dated pane task and suite results above are not separate end-to-end acceptance of every fix. |
| [Prompt 8: Basalt benchmark](https://github.com/sumoward/pi-legion-setup/blob/main/docs/BASALT-BENCHMARK-RUNBOOK.md) | Loopback-only harness and gate tests for Basalt drafter on/off and Ollama 9B/27B, with throughput, tool validity, patch and thermal evidence. | Mock-tested only for the formal gate. No formal live run or verdict recorded. |
| [Prompt 9: backend profiles and WSL Free Mode](https://github.com/sumoward/pi-legion-setup/blob/main/docs/BACKEND-PROFILE-RUNBOOK.md) | Explicit Basalt and Ollama rollback profiles, with an isolated WSL launcher for fail-closed local inference. See [Model Routing & Free Mode](https://github.com/sumoward/pi-legion-setup/wiki/Model-Routing-and-Free-Mode). | Switch and isolation acceptance are mock-tested only. No live Prompt 9 switch recorded; the earlier Basalt default is separate. |
| [Prompt 10: Strata trial](https://github.com/sumoward/pi-legion-setup/blob/main/docs/STRATA-TRIAL-RUNBOOK.md) | Pinned, opt-in trial controller and manifest; one Pi pane, one engine at a time, with Ollama rollback. Strata is not a default or an ordinary profile switch target. | Mock-tested only; the live trial was not run. |
| [Prompt 11: VRAM scheduling and observability](https://github.com/sumoward/pi-legion-setup/blob/main/docs/VRAM-SCHEDULER-RUNBOOK.md) | Guarded modes A (Ollama 9B + Whisper), B (Basalt), C (Ollama 27B), D (opt-in Strata) and E (Whisper only). JSONL events feed dashboard and alert reports for timing, failed admissions and rollback; optional inference records add throughput, tool success and estimated savings. | Only read-only `status` was verified live. A–E switches and dashboard/alert behavior are mock-tested only. |
| [Prompt 12: hardening, backup and rollback](https://github.com/sumoward/pi-legion-setup/blob/main/docs/LEGION-HARDENING-RUNBOOK.md) | Pinned tools, [supply-chain and loopback checks](https://github.com/sumoward/pi-legion-setup/blob/main/docs/SUPPLY-CHAIN.md), and a Windows/WSL config backup and restore helper. The runbook covers a disposable restore, fresh-clone check, one-component migration, re-benchmark and rollback. | Setup and restore are mock- or fixture-tested only; the live backup and rollback rehearsal was not run. |
| [Prompt 13: Mistral API tier](https://github.com/sumoward/pi-legion-setup/blob/main/docs/MISTRAL-API-TIER-RUNBOOK.md) | The [plan](https://github.com/sumoward/pi-legion-setup/blob/main/docs/MISTRAL-API-TIER-PLAN.md) and [implementation (#10)](https://github.com/sumoward/pi-legion-setup/pull/10) are merged. Local Qwen remains Tier 0 and the default; Nano and Flash are explicit opt-ins with a `$1/day` trial cap. | Pi Eval uses a loopback mock only. No live cloud verification, signup, dispatch, or spend is recorded. Paid evaluation requires the live Prompt 8/9 gates and Brian's approval. |
| [Kimi pricing (#9)](https://github.com/sumoward/pi-legion-setup/pull/9) | Windows, WSL and Basalt example configs match the uncached Kimi comparison rates in observability. See [Model Routing & Free Mode](https://github.com/sumoward/pi-legion-setup/wiki/Model-Routing-and-Free-Mode) for pricing and ledger details. | Config and estimated savings only; no live billing verification. |

## Future Updates

- **Mistral live evaluation:** Record Nano and Flash outcomes separately once an authorised live evaluation is complete. Keep API mocks separate from live evidence.
- **Efficiency changes:** Add merged changes and their test or rollout evidence under the relevant runbook above. Do not infer live performance from fixture output.
