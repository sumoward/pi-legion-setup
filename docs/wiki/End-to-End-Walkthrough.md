# End-to-End Walkthrough ($0.00 Free Mode)

Use the [Muse structured handoff runbook](https://github.com/sumoward/pi-legion-setup/blob/main/docs/QUEUE-GATES.md#7-muse-verify-structured-handoffs-on-the-legion)
for the disposable-repository verification procedure. The structured workflow is
mock-tested only; this is not a record of a Legion run.

Structured jobs run headlessly in WSL after checking the resident local profile. The operator
dispatches the lead's planning stage and worker1's build, commits worker1's
changes and freezes the candidate. Worker2 reviews independently and shell runs
real tests, each on a separate snapshot of the frozen commit. `job-done` only
asks Brian to approve after both receipts pass. Only Brian confirms the exact
candidate via `approve-merge` for real work; do not merge the verification demo.
If a stage stops or the candidate drifts, inspect the recorded evidence and
use `job-revise` to start a new revision without reusing old receipts.

For the separate interactive interfaces, see [[Swarm Operations & Architecture|Swarm-Operations]]
and [[Voice & Dispatch Interfaces|Voice-and-Dispatch-Interfaces]].
