# Using Pi Swarm

What Pi Swarm is, why it exists, and how to use it day to day on the Legion.
Every command here was run on the Legion on 29 December 2026 unless it says otherwise.

## What it is

Pi Swarm is a small team of AI coding agents that runs on your own laptop. You give it a
job. One agent plans it, one builds it, one tests it and one judges the result. You decide
whether to keep the work.

| Part | What it does |
|---|---|
| **Basalt** | Runs the AI model, `qwen4`, on the graphics card. Everything else asks it for answers. |
| **Pi** | The agent program. Each agent is a copy of Pi with its own role. |
| **Queue** | Holds jobs and runs them one at a time, checking every 10 minutes. |
| **Agent wall** | Five terminal panes for working with agents directly: a lead, three workers and a shell. |
| **CPU Whisper** | Turns speech into text on the processor, so it does not compete with Basalt. |
| **Live views** | Show what is running, in the browser or a terminal. They cannot change anything. |

## What it is for

- **Free everyday work.** The local model has no per-use charge, so you can run small jobs
  all night. You pay for electricity, not tokens.
- **Privacy.** Queue jobs run in a sandbox that can only reach the local model. Your code
  does not leave the laptop.
- **Saving paid agents for hard problems.** Let the free model do the routine work.
- **Work you can check.** Each job gets its own copy of the project (a Git worktree) and its
  own branch. Nothing is merged, published or paid for without you.

It suits small, clear jobs: add a test, write a script, fix a described bug, tidy a document.
It is weaker on vague requests, large designs and changes across many files. Of the first 38
queue jobs, 20 were done and 18 failed. Half of the 20 were small checks. Most of the failures
were bigger feature jobs that ran out of their work limit or stopped partway. So keep jobs
small, and read the result before you trust it.

## See what is happening

**In a terminal.** In PowerShell:

```powershell
wsl -d Ubuntu -e bash -lc "~/pi-swarm.sh watch"
```

In Ubuntu, type `~/pi-swarm.sh watch`. Or double-click `scripts\Pi-Swarm-Watch.cmd` in the
Windows copy of this project. Press Ctrl+C to close it; the swarm keeps running.

![Terminal view with the model, queue, active job and finished jobs](../assets/using/terminal-view.png)

**In the browser.** Open <http://127.0.0.1:8790/live>. It follows the running job. Click any
job to read its output, including finished ones. Each job shows when it started or finished.

![Live page with the running job, its role and finished jobs](../assets/using/live-page.png)

Other pages: <http://127.0.0.1:8790> is the full history, and
<http://127.0.0.1:8790/voice> is the voice page.

## Give it a job

This example is safe to copy. In Ubuntu, make a project for it:

```bash
mkdir -p ~/code/my-first-job && cd ~/code/my-first-job
git init -b main && git commit --allow-empty -m "Start"
```

Save this as `~/my-job.json`:

```json
{
  "id": "my-first-job-1",
  "title": "Add a greeting script",
  "purpose": "Try the queue with a small, safe job",
  "prompt": "Create hello.py. It prints exactly: Hello from the swarm. Change nothing else.",
  "createdBy": "me",
  "repo": "/home/sumow/code/my-first-job",
  "localProfile": "basalt",
  "plan": {
    "why": "Check that a queue job runs from start to finish",
    "how": "Add one small Python file",
    "successCriteria": ["python3 hello.py prints Hello from the swarm"],
    "nonGoals": ["Merging, pushing or changing any other file"],
    "inputs": ["The empty my-first-job repository"],
    "stopConditions": ["hello.py already exists"],
    "assumptions": ["Basalt is running"]
  },
  "acceptanceCriteria": ["python3 hello.py prints exactly: Hello from the swarm"],
  "verifyArgv": ["python3", "hello.py"],
  "idempotent": false,
  "budgetCapUsd": 0.0,
  "timeoutSec": 1200,
  "humanApprovalRequired": ["merge", "publish", "send", "spend"]
}
```

Send it, and start the queue now instead of waiting up to 10 minutes:

```bash
~/pi-supervisor.sh submit < ~/my-job.json
systemctl --user start --no-block pi-supervisor.service
```

The version of this job used for these pictures took about a minute. For your own jobs:

- Use a new `id` each time. A repeated one is ignored.
- Every part of `plan` is required. It makes you say what "done" means.
- Set `verifyArgv` to a real test command. Without it, only the agents' opinions count.

## Keep or reject the result

See what happened:

```bash
~/pi-supervisor.sh morning 1
```

![Queue totals and the decision log for one job](../assets/using/job-result.png)

`done` means the tester and the judge both passed it. `needs_review` means it ran without
them. Either way, look for yourself. The files are not committed yet:

```bash
cd ~/code/.worktrees/my-first-job/my-first-job-1
git status -s
python3 hello.py
```

To keep the work:

```bash
git add -A && git commit -m "Add greeting script"
cd ~/code/my-first-job && git merge pi/my-first-job-1
git worktree remove ~/code/.worktrees/my-first-job/my-first-job-1
git branch -d pi/my-first-job-1
```

To reject it, leave it alone. Your project has not changed.

## Work with an agent directly

```bash
~/pi-swarm.sh attach
```

![Agent wall with a lead, three workers and a shell](../assets/using/agent-wall.png)

Click a pane and type. To leave, press Ctrl+B, let go, then press D. The agents keep running.
[More shortcuts](https://github.com/sumoward/pi-legion-setup/blob/main/docs/HOTKEY-CHEAT-SHEET.md).

## Use your voice

- **Anywhere in Windows:** hold Right Ctrl, speak, let go. The text is typed where your cursor
  is. It never presses Enter. Press Esc while holding to cancel.
- **To an agent:** open <http://127.0.0.1:8790/voice>, record, check the text and send it.

![Voice page](../assets/using/voice-page.png)

Short clips take about 5 to 9 seconds, because Whisper is using the processor.

## Choose the right agent

Start free. Move up only when the free model fails or the job plainly needs more.

| When | Use | Cost | Where your code goes |
|---|---|---|---|
| Routine or private work | Pi Swarm on Basalt | $0 | Stays on the laptop |
| Basalt is broken | Ollama with a smaller model | $0 | Stays on the laptop |
| A second opinion from a different AI | OpenCode, Copilot or Antigravity free tiers | $0, limited | Their cloud |
| Bigger changes and pull requests | Devin, Claude Code | Your plan or credits | Their cloud |
| Planning and review by chat | Muse | Your plan | Their cloud |
| Hard problems, by choice | Kimi | Paid per use | Their cloud |

List them in order, with what is ready (nothing is sent and nothing is spent):

```bash
cd ~/code/pi-legion-setup
python3 scripts/provider_registry.py check --probe
python3 scripts/provider_registry.py route --policy free
```

**You switch agents yourself today.** Git is what makes that easy: commit the work on its
branch, open the other tool in the same project, and tell it the goal, the branch and what
failed. Automatic switching is a [plan](https://github.com/sumoward/pi-legion-setup/blob/main/docs/AGENT-FAILOVER-PLAN.md), not a feature.

## Start, stop and update

The Legion starts everything itself after a reboot. Allow a minute after signing in, and keep
games closed until then: Basalt needs about 10.5 GB of free graphics memory to load.

| To | Run in Ubuntu |
|---|---|
| Stop new jobs starting, even after a reboot | `~/pi-supervisor.sh pause "reason"` |
| Start them again | `~/pi-supervisor.sh resume "reason"` |
| Cancel one job | `~/pi-supervisor.sh cancel JOB-ID "reason"` |

To update, run this in PowerShell. It takes two to three minutes and runs a test job:

```powershell
wsl.exe -e bash -lc 'cd ~/code/pi-legion-setup && git fetch github main && git show github/main:wsl/update-legion.sh > /tmp/u.sh && bash /tmp/u.sh'
```

It should end with `FINISHED`.

## When something looks wrong

Open the live view first; it shows which part is down. Then read the start-up log:

```powershell
Get-Content C:\Users\sumow\PycharmProjects\pi-legion-setup\logs\autostart-latest.log
```

![A healthy start-up log](../assets/using/startup-log.png)

A good start ends with `ExitCode=0`. `~/pi-swarm.sh status` always says Ollama is
unreachable while Basalt runs. That is normal: only one of them can use the graphics card.
See [[Troubleshooting & FAQ|Troubleshooting-and-FAQ]] for the rest.
