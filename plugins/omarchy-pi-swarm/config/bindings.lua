-- Pi Swarm hotkeys (Omarchy Quattro, ~/.config/hypr/bindings.lua).
-- Audit first, never move an existing binding:
--   omarchy-pi-swarm hotkeys --audit ~/.config/hypr/bindings.lua
-- Only add a line below if the audit reports it free.
o.bind("SUPER + CTRL + SHIFT + S", "Pi Swarm: toggle panel", "omarchy-shell io.github.sumoward.pi-swarm togglePanel")
o.bind("SUPER + CTRL + SHIFT + ALT + S", "Pi Swarm: swarm workspace", "~/.local/bin/omarchy-pi-swarm workspace")
o.bind("SUPER + CTRL + SHIFT + D", "Pi Swarm: open dashboard", "~/.local/bin/omarchy-pi-swarm dashboard")
o.bind("SUPER + CTRL + SHIFT + Q", "Pi Swarm: queue status", "~/.local/bin/omarchy-pi-swarm notify --kind blocked --title \"Pi Swarm queue\" --body \"$(~/.local/bin/omarchy-pi-swarm status --tmux)\" --no-wait")
