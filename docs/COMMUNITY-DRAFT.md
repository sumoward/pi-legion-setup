# Pi Swarm community note — draft, not published

**Proposed title:** A local-first coding swarm on one Windows + WSL machine

> Pi Swarm gives the lead, two workers and a verification shell separate
> panes. Workers use isolated Git worktrees, so parallel edits don't collide.
> Windows hosts the local model; WSL shares it over loopback. On a constrained
> GPU, switching from Basalt to Ollama 9B restores room for local dictation.
> I can see the work in each pane, and I decide what merges.
>
> If you try the stock Ollama/tmux setup, start with the README. For local-only
> inference, use the isolated WSL launcher, not just the legacy `/free` toggle.
> Share which commit, model digest and runtime versions you used, and whether
> your results came from fixtures or real hardware.

**Before publication:** Brian reviews the draft and approves the venue.
Use only redacted live screenshots after the
[Legion evidence checklist](LEGION-HARDENING-RUNBOOK.md#5-capture-and-label-the-evidence)
passes. Do not present the storyboard or mock timing as a live demo. Welcome
reproducible, redacted reports under the [contribution guide](../CONTRIBUTING.md)
and [code of conduct](../CODE_OF_CONDUCT.md); security reports stay private
under the [security policy](../SECURITY.md).
