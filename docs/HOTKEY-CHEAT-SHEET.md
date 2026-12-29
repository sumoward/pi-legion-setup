# Pi Swarm hotkeys: tmux wall and Herdr

Press the prefix, release it, then press the listed key. Both tools default to
**Ctrl+B**, but the tool that receives the prefix determines what happens.
Prefer separate terminal tabs for Herdr and tmux to avoid a prefix conflict.

## tmux: `pi:wall` / `pi:ops`

Attach with `~/pi-swarm.sh attach` (or `tmux attach -t pi:wall`). The wall panes
are labeled `lead`, `worker1`, `worker2`, `worker3`, and `shell` by
default; `ops` is a separate window. A new wall started with
`PI_WORKER_COUNT=2` has no `worker3`. Use the role label rather than a pane
number with `swarm wall send` or `swarm wall peek`.

| Action | Default keys |
| --- | --- |
| Move to an adjacent pane | Ctrl+B, arrow key; or click its pane |
| Select the `wall` or `ops` window by name | Ctrl+B, w, then choose with arrows and Enter |
| Toggle the zoom of the current pane | Ctrl+B, z |
| Read scrollback | Mouse wheel, or Ctrl+B, [ and arrows/Page Up; q exits copy mode |
| Detach without stopping any pane | Ctrl+B, d |

[`config/tmux.conf`](../config/tmux.conf) enables mouse focus and scroll,
extended keys, and labeled borders; it does not change the default prefix.
`tmux list-keys -T prefix` shows the bindings loaded on the running server.

## Herdr: `view-wall`

Run `swarm herdr launch` from an interactive terminal, or add
`--session NAME --config /path/to/config.toml` for an existing custom setup.
The verified binary is installed separately; `swarm herdr status` prints its
version. These defaults are from the [Herdr v0.9.5 keyboard reference](https://github.com/herdrdev/herdr/blob/v0.9.5/docs/next/website/src/content/docs/keyboard.mdx).

| Action | Default keys |
| --- | --- |
| Show the active keymap (including overrides) | Ctrl+B, ? |
| Focus an adjacent pane | Ctrl+B, h/j/k/l (left/down/up/right); or click the pane |
| Toggle zoom on the focused pane | Ctrl+B, z |
| Next / previous tab | Ctrl+B, n / p |
| Open the workspace picker | Ctrl+B, w |
| Read pane history in copy mode | Ctrl+B, [ |
| Detach without stopping the session | Ctrl+B, q |

If the launcher uses a custom config, trust its active keymap over these
defaults. These are multiplexer bindings, not Pi send/merge shortcuts.
