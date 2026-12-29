# Switchboard: start on boot (SB-22)

One page. Two user services, installed by `switchboard/install.sh`
(pattern: `wsl/install-systemd-autostart.sh`, no sudo):

- `pi-switchboard.service` — the gateway: page, `/health` and `/ws`,
  bound to `127.0.0.1:8793` only.
- `pi-speech.service` — the speech engine (enable is skipped while the
  `pi-speech` binary is not on PATH).

The device token lives only in `~/.config/switchboard/switchboard.env`
(chmod 600). It is generated once, never printed, never committed.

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
only accepts exact Host values, so add the hostname Serve printed to
`SWITCHBOARD_ALLOWED_HOSTS=` in `~/.config/switchboard/switchboard.env`
and restart the service. Never paste a tailnet or machine name into
any file in this repository.

## Moving to the Dell

1. On the new machine, clone this repository and run
   `bash switchboard/install.sh`. The units record the checkout path
   at install time (`__REPO_DIR__` is substituted by the installer),
   so nothing machine-specific is baked into the files.
2. Bring the token: copy `~/.config/switchboard/switchboard.env`
   (chmod 600), or let the installer make a fresh one and retype it
   into the page.
3. The ledger (task history) lives in `~/.local/share/switchboard/`;
   copy it too if you want the old tasks.

## Going back

On the old machine, run `bash switchboard/install.sh --uninstall`.
The units are removed and disabled; the token file and `~/pi-logs`
are kept, so returning is just an install run again.
