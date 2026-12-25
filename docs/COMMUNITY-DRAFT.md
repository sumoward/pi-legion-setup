# Pi Swarm community note — draft, not published

**Proposed title:** A local-first coding swarm on one Windows + WSL machine

> Pi Swarm's default interactive wall has a lead, three workers, and a
> plain shell. A structured job uses one writable Git worktree, then reviews
> and tests the committed candidate in separate snapshots.
> Windows hosts the local model; WSL shares it over loopback. CPU Whisper
> keeps dictation local while Basalt holds the GPU; Ollama 9B is the
> rollback profile for GPU Whisper.
> I can see the work in each pane, and I decide what merges.
>
> If you try the stock tmux launcher, start with the README. For local-only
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
