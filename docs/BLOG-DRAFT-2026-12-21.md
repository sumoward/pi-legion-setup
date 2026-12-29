# Draft — do not publish without my approval

<!-- Blog draft, first person singular. Prepared 21 December 2026.
     Updated 29 December 2026: "The reboot that broke everything" and the two sections
     after it. New facts checked against main 844a9fd and the Legion's own logs. -->

# I let my gaming laptop build its own coding swarm

I had a gaming laptop, a local model, and a simple question: how much
useful software can I build without paying per token?

My answer so far is Pi Swarm. I run a lead agent that plans and
delegates, workers that build in isolated git worktrees so they cannot
trample each other, and a verification step that runs tests before
anything reaches me. I watch the panes. I set the budget. I decide
what merges. Nothing merges without me.

## Free and local first

I built Pi Swarm around the machine I already have. On my Legion,
Basalt serves a local Qwen model (`basalt/qwen4`) and Pi runs the
agents against it on loopback. My code and prompts stay on my machine
for everyday work, and I do not get a per-token bill for that lane.
I keep Ollama and tmux as a rollback, and I treat paid models as
optional escalation behind explicit caps — useful sometimes, never
the default.

That positioning matters more to me than any single model. Models
change every few weeks. A thin layer that routes work, checks it,
and records what it cost survives the churn. I do not need another
general orchestrator. I need policy, routing, evaluation, and a
ledger, on hardware I own.

## Pi Swarm enhancing Pi Swarm

My motto for the project is simple: **Pi Swarm enhancing Pi Swarm.**

I want the swarm to build itself in the open, mostly with free local
models, with occasional paid help for review or hard problems. That
only means anything if I can prove what built what. So I added a
build/model ledger: each build records the provider, the exact
model, whether it was free, local, subscription, or paid, what it
cost when that is known, and how it turned out.

I am strict about one rule in that ledger: I claim $0 only when the
recorded cost is explicitly zero. Unknown stays unknown. I would
rather publish a smaller honest number than a bigger invented one.

## The first factory run

Single-feature mode is still my default: I give the swarm one job
and it splits the work across workers. Factory mode is the opt-in
step up, where I hand it several features at once, each in its own
worktree, with file-ownership hints, cost caps, a kill switch, and
an eval gate before anything joins the merge queue.

On 21 December 2026 I ran live supervised factory runs on the
Legion: lead plus three workers, all on the free local lane.
I ended the day with eight factory features merged and proven $0
in my ledger — three in the Pi Swarm repo itself and five for my
Spot Ghost Buses app. Each run stopped at the merge queue, exactly
as I designed it to. I am not claiming unattended trust. I am
claiming supervised runs, on my own hardware, with no paid lane
touched.

## What I learned

I learned that evaluation is the hard part. An easy test suite
flatters a local model. I had to build harder multi-file tasks, a
warm-up gate so a cold model does not fail on loading time, and
scoring that leaves blocked runs unscored instead of quietly
counting them either way.

I also learned that visibility is a feature. A read-only status API,
a ledger page, and a factory summary mean I can see the queue, the
current task, the blocked items, and the cost from my phone without
giving any of those surfaces the power to merge or spend.

## The reboot that broke everything

By late December every test was green. Then I restarted the laptop, and
the swarm did not come back.

The model was running, but under the wrong name, so every other part
refused to talk to it. Behind that was a second fault: my agents started
while the model was still loading, were turned away, and quit. Behind
that was a third. My update script had never copied one small settings
file, so the agents would have quit anyway.

None of my tests had caught any of this, because each one checked a part
on its own. What failed was the order things happen in on a cold machine
in the middle of the night.

I worked through it with Claude Code: it traced the faults, wrote the
fixes and ran the checks, and I decided what merged. After the third fix
I restarted again and kept my hands off the keyboard. Twenty-nine seconds
after the start-up task began, the model was answering. The agents, the
queue and the dictation were all back.

## Two models, one graphics card

My speech-to-text and my coding model both wanted the graphics card, and
there is not room for both. I had been treating that as a choice. It
was not. Speech-to-text runs well enough on the processor: a short clip
takes a few seconds instead of a fraction of one, and it no longer takes
anything from the agents.

Testing it with real speech instead of a stand-in found one more bug. My
voice page was waiting minutes for the copy I had switched off before it
tried the one that was running.

## Being honest about free

Free has limits, and I would rather say so. Of the first 38 jobs in my
queue, 20 finished and 18 failed. Half the ones that finished were small
checks. Most of the ones that failed were bigger features that ran out
of room or stopped partway.

That tells me what the local model is for: small, clear jobs with a real
test at the end, run as often as I like, for the price of the
electricity. It does not replace the paid agents. It means I can keep
them for the work that needs them.

## Where I take it next

The next idea is to let a job move on by itself. It would start free on
my laptop, and only if it fails its tests would it go to the next account
where I still have something to use. When everything is used up, it
would come home to the local model, which never runs out. That is a plan,
not a feature. First I want the swarm to write down when it would have
moved, so I can see if it is worth building.

I want a lighter path for lesser machines, so a small laptop can
still act as the control plane even when it cannot run a useful
coding model itself. I want the eval gate to earn more trust before
I let factory mode run with less supervision. And I want every
future claim I make about cost to come straight out of the ledger.

I started with a gaming laptop and a question about cost. I now
have a swarm that helps build itself, proves what it spent, and
still waits for me at the merge button. That is the trade I wanted.
