# Dell Pi → Legion Pi Swarm, with visible Ollama fallback

Typed prompts in Pi on the Dell go over SSH (Tailscale, key auth, no new ports)
to `wsl/pi_ask.py` on the Legion:

1. Basalt `/health` and `/v1/models`, then the `lead` pane of the Herdr
   `pi-swarm` workspace, are checked.
2. Healthy: the prompt is submitted to the lead with `herdr agent prompt` and
   the lead's final message is returned.
3. Basalt is idle: it is woken first (up to 60 s, `PI_BASALT_WAKE_SEC`).
4. Basalt is not running: Legion Ollama `qwen3.5:9b` answers instead, with
   read-only tools. If Basalt is running but cannot take the request, nothing
   else is loaded and the answer is `[not handled: ...]`.

The first line of every answer is one of:

| First line | Meaning |
| --- | --- |
| `[handled by: Pi Swarm lead in Herdr, <provider>/<model>]` | Swarm answered |
| `[handled by: FALLBACK Legion Ollama ollama/qwen3.5:9b, not the swarm: <reason>]` | Fallback answered |
| `[handled by: Pi Swarm lead in Herdr, NO ANSWER: ...]` | The lead took the request but did not finish it. It is not re-run, so work is never done twice. The exception: Basalt stopped running and the lead had called no tool, which falls back |
| `[not handled: ...]` | Nothing answered, the lead is busy, or the Legion is unreachable |

## Behaviour to know

- Tools (files, shell) run **on the Legion**, not on the Dell. The fallback
  starts in the lead's directory, or `~/code/pi-legion-setup` (`PI_REPO`) if
  Herdr cannot say.
- The lead keeps its conversation between requests. Fallback answers are
  one-shot and remember nothing.
- A lead that is working, blocked, or already serving a Dell request counts as
  unavailable, so the request is not handled; send it again shortly.
- A lead on any provider other than `basalt` or `ollama`, or whose model cannot
  be verified, is never prompted.
- Slash commands and `!` commands stay on the Dell. Images are refused.
  Esc does not cancel a request already sent.
- The wait limit is 900 s (`PI_ASK_TIMEOUT` on the Legion).
- Basalt holds most of the GPU memory, so Ollama is never loaded beside it.
- `pi -ne` on the Dell starts Pi with extensions off, so without routing.

## Install: Legion (WSL, user `sumow`)

The Legion checkout has commits that are not on GitHub, so take only the two
new files instead of switching branches.

```bash
cd ~/code/pi-legion-setup
git remote -v                      # find the GitHub remote; assumed `github` below
ls wsl/pi_ask.py extensions/legion/pi-swarm-model.ts  # expect "No such file"; stop if either exists
git fetch github devin/1798418428-dell-pi-swarm-routing
git checkout FETCH_HEAD -- wsl/pi_ask.py extensions/legion/pi-swarm-model.ts
mkdir -p ~/.pi/agent/extensions
cp extensions/legion/pi-swarm-model.ts ~/.pi/agent/extensions/   # records each agent's live model

herdr --version                    # tested with 0.9.5
herdr integration install pi       # lets the script find the lead's session file
python3 wsl/pi_herdr_swarm.py      # ensures lead and workers exist
pi --list-models | grep -E 'basalt +qwen4|ollama +qwen3.5:9b'   # expect both
```

Then, in the Herdr `pi-swarm` **lead** pane: `/quit`, run `pi` again, and pick
`/model basalt/qwen4`.

Verify on the Legion:

```bash
echo 'Reply with the single word OK' | python3 wsl/pi_ask.py
```

Expect `[handled by: Pi Swarm lead in Herdr, basalt/qwen4]`, and the request
visible in the lead pane.

## Install: Dell (Omarchy, user `sumom`)

SSH must reach the Legion's **WSL** user without a password:

```bash
ssh -o BatchMode=yes sumow@gaming-1 'echo "Reply OK" | python3 ~/code/pi-legion-setup/wsl/pi_ask.py'
```

Expect a swarm label. If the host has another name, add it to `~/.ssh/config`:

```
Host gaming-1
    HostName <the Legion's Tailscale name>
```

Install the extension:

```bash
git clone -b devin/1798418428-dell-pi-swarm-routing https://github.com/sumoward/pi-legion-setup.git ~/code/pi-route
mkdir -p ~/.pi/agent/extensions
cp ~/code/pi-route/extensions/dell/pi-swarm-route.ts ~/.pi/agent/extensions/
pi --version                       # tested with 1.12.0
omarchy default agent              # expect pi
```

Restart Pi. `PI_LEGION_SSH` (default `sumow@gaming-1`) and `PI_LEGION_ASK`
(default `python3 ~/code/pi-legion-setup/wsl/pi_ask.py`) override the target.

## Verify from the Dell

Open Pi the usual way (the default-agent launcher) and send `Reply OK`. Expect
the swarm label, with the request visible in Herdr on the Legion.

The failure cases can be forced for one run without stopping any service:

```bash
R='python3 ~/code/pi-legion-setup/wsl/pi_ask.py'
# Basalt health check fails -> FALLBACK
PI_LEGION_ASK="PI_BASALT_URL=http://127.0.0.1:1 $R" pi -p 'Reply OK'
# Swarm dispatcher check fails while Basalt runs -> [not handled: ...]
PI_LEGION_ASK="HERDR_BIN=/bin/false $R" pi -p 'Reply OK'
# Legion unreachable -> [not handled: ...]
PI_LEGION_SSH=sumow@no-such-host pi -p 'Reply OK'
```

## Roll back

```bash
rm ~/.pi/agent/extensions/pi-swarm-route.ts                     # Dell
rm ~/.pi/agent/extensions/pi-swarm-model.ts                     # Legion
git -C ~/code/pi-legion-setup rm -f --quiet wsl/pi_ask.py extensions/legion/pi-swarm-model.ts
```
