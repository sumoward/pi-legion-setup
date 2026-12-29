# Pi Swarm Live Terminal

Open **https://gaming-1.<tailnet>.ts.net/live** on a phone or Dell connected
to Brian's tailnet. The page is read-only. It opens the first running job
when available; tap another job in the queue to watch its pane or read
its last logged output. Refresh is automatic every 2.5 seconds while a
request isn't already running. On the Legion, use <http://127.0.0.1:8790/live>.

The top row shows the model, dictation, queue, agent wall and code version. Each job shows when
it started or finished, and a running job shows which of its four roles is working. Click a
finished job to read its log.

![Live page](assets/using/live-page.png)

For the same view in a plain terminal, run `~/pi-swarm.sh watch` in Ubuntu, or double-click
`scripts\Pi-Swarm-Watch.cmd` in Windows.

## Install on the Legion (Ubuntu WSL)

After the PR is merged, run as the Pi Swarm operator:

```bash
cd ~/code/pi-legion-setup
git fetch github main && git merge --ff-only github/main
python3 -m unittest discover -s tests -p 'test_live_terminal.py' -v
systemctl --user restart pi-swarm-dashboard.service
systemctl --user status --no-pager pi-swarm-dashboard.service
ss -ltn 'sport = :8790'
curl -fsS http://127.0.0.1:8790/live -o /dev/null
curl -fsS http://127.0.0.1:8790/live/api/jobs | python3 -m json.tool
```

Confirm port 8790 listens only on `127.0.0.1`. Check the existing Serve
configuration before adding the new mount. Stop if Funnel is active on this
HTTPS listener or if `/live` is already in use.

```bash
tailscale serve status
tailscale funnel status
tailscale serve --bg --set-path /live http://127.0.0.1:8790/live
tailscale serve status
tailscale funnel status
curl -fsS https://gaming-1.<tailnet>.ts.net/live -o /dev/null
curl -fsS https://gaming-1.<tailnet>.ts.net/live/api/jobs | python3 -m json.tool
```

Verify Serve still routes `/` to `http://127.0.0.1:3773`, and routes only
`/live` to the dashboard's live terminal path. Funnel must remain off: do
not use Funnel or expose port 8790.

## Verify with a job

While a normal queue job is running in Herdr, open the tailnet URL on a phone or
Dell. Pick its Running entry and confirm the source says **Live Herdr pane**
and the text updates without reloading the page. When the job finishes,
confirm it moves to Done or Failed and the same selection shows **Supervisor
log** after Herdr closes the pane. If there is no job running, wait for the
normal supervisor workflow; don't start a second supervisor to test this.

The page includes every active job and up to 50 recent finished jobs. Output
is a bounded text snapshot, not an interactive shell. Structured headless log
events are omitted because they can contain prompts and tool payloads that
were never shown in a pane. Secret-pattern filtering is best effort; do not
put secrets in job output or share the URL outside the authorized tailnet.

## Roll back tailnet access

```bash
tailscale serve --set-path /live off
tailscale serve status
```

Confirm only the live mount was removed; the existing root proxy stays up.
