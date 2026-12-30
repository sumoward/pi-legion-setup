# Switchboard: start on boot (SB-22)

One page. Two user services, installed by `switchboard/install.sh`
(pattern: `wsl/install-systemd-autostart.sh`, no sudo):

- `pi-switchboard.service` — the gateway: page, `/health` and `/ws`,
  bound to `127.0.0.1:8793` only.
- `pi-speech.service` — the speech engine, bound to `127.0.0.1:8794`.

Two private files in `~/.config/switchboard/` (chmod 600), generated once,
never printed, never committed: `switchboard.env` holds the device token
you type into the page, and `pi-speech.env` holds the engine's own token.

## Before the first start

```sh
sudo apt-get install python3-websockets     # the gateway needs it
```

For voice, link the speech engine and its model folder (typing works
without them):

```sh
mkdir -p ~/.local/bin ~/.local/share
ln -s /path/to/pi-speech ~/.local/bin/pi-speech
ln -s /path/to/its/data ~/.local/share/pi-speech
```

The installer does not enable a service whose needs are missing, and says
which. Run it again after adding them.

## Start

```sh
bash switchboard/install.sh            # real run: copy, enable, start
bash switchboard/install.sh --dry-run  # preview; changes nothing
```

Running the installer twice is safe: identical units are skipped and
the existing token is kept. If user systemd is unavailable the units
are still copied and the script says `SYSTEMD_USER=UNAVAILABLE`.
Linger is enabled when `loginctl` exists, so the services start at
boot without anyone signing in.

## Stop

```sh
systemctl --user stop pi-switchboard.service pi-speech.service   # until next boot
systemctl --user disable --now pi-switchboard.service pi-speech.service
bash switchboard/install.sh --uninstall   # remove the units; keeps token and logs
bash switchboard/install.sh --uninstall --dry-run   # preview the removal
```

## Health

```sh
systemctl --user status pi-switchboard.service
curl --noproxy '*' http://127.0.0.1:8793/health   # one JSON object, no token needed
journalctl --user -u pi-switchboard.service -n 50
```

## Private access through Tailscale Serve

The gateway never binds beyond loopback. To reach it from your own
devices, publish it on your tailnet with Tailscale Serve:

```sh
tailscale serve --bg --https=443 8793
tailscale serve status        # shows the hostname Serve gave you
```

Serve checks your tailnet login first; nothing is public. The gateway
only accepts exact names, so add the hostname Serve printed to
`~/.config/switchboard/switchboard.env`, twice, and restart the service:

```sh
SWITCHBOARD_ALLOWED_HOSTS=<hostname>
SWITCHBOARD_ALLOWED_ORIGINS=https://<hostname>
```

 Never paste a tailnet or machine name into
any file in this repository.

## Moving to the Dell

1. On the new machine, clone this repository and run
   `bash switchboard/install.sh`. The units record the checkout path
   at install time (`__REPO_DIR__` is substituted by the installer),
   so nothing machine-specific is baked into the files.
2. Bring the tokens: copy `~/.config/switchboard/` (files chmod 600), or let the installer make a fresh one and retype it
   into the page.
3. The ledger (task history) lives in `~/.local/share/switchboard/`;
   copy it too if you want the old tasks.

## Going back

On the old machine, run `bash switchboard/install.sh --uninstall`.
The units are removed and disabled; the token files and `~/pi-logs`
are kept, so returning is just an install run again.

## After a restart, and backups

- A task you had confirmed but that was not sent yet waits until you open the page. You are told, and it is sent 10 seconds later unless you say "no".
- A task that was being sent at that moment is marked `unknown` and you are told, because it may or may not have arrived. It cannot be cancelled from here; check with that AI.
- While the gateway runs, it copies the ledger once a day to `~/.local/share/switchboard/backups` and keeps the newest 14 copies. It also deletes conversation text older than 90 days. Tasks, events, approvals and costs are kept.
- An AI's own program gets only basic settings from the gateway, never its keys or tokens. It still runs as your user, so it could read files your user can read, including `~/.config/switchboard/switchboard.env`.
