# Financial Times theme

FT look as a proper theme, not scattered hex values: `financial-times.json`
is the token source of truth (salmon paper `#fff1e5`, card `#fff7ef`, ink
`#33302e`, muted `#66605c`, claret `#990f3d`, teal `#0d7680`, rule
`#ccc1b7`, serif display). The Pi Swarm plugin QML carries these tokens
only, and tests fail if QML introduces a non-FT colour.

`herdr.toml` is the Herdr sync snippet (same tokens). Both the full
Omarchy theme-directory mapping and Herdr key names are **UNVERIFIED**
until applied on the Dell — check there, then update this file with what
actually worked. Warning/urgent status colours stay meaningful: blocked
is claret/urgent, queued/unknown is warning, running/PR-ready is teal.
