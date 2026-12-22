# Offline build: pack manifest, validator, storage planner, Essentials slice

First concrete slice of [OFFLINE-PREPPER-TRACK.md](OFFLINE-PREPPER-TRACK.md),
from the 2026-12-21 offline/prepper research. It describes and checks
offline content packs; it **downloads nothing** and contains no network
code. Downloading, serving (kiwix-serve), RAG and the installer are
later slices.

## What exists now

`swarm-history/offline_packs.py` (stdlib only) provides:

1. **Pack manifest schema (v1)** — each pack records id, kind
   (`kiwix-zim`/`library`/`maps`/`model`/`education`/`app`/`docs`/
   `service`), installed-size estimate (`sizeGb`, number or
   `[low, high]`, optionally per tier), licence text + licence class
   (`permissive`/`copyleft`/`non-commercial`/`proprietary`/`unknown`),
   tiers, source URL, SHA-256 (null until recorded from the actual
   artefact — never invented), and safety flags.
2. **Validator** (`validate_manifest`) enforcing, not just recording:
   - non-commercial content (e.g. wikiHow/iFixit/IFRC/WHO-derived
     CC BY-NC-SA, Khan Academy) is flagged in personal builds and is
     an **error** in a commercial build — a commercial library must be
     rebuilt without NC sources;
   - copyleft packs (Kiwix `kiwix-tools`/`kiwix-lib` are GPLv3) must
     declare `separateService: true` — run as a separate
     process/service such as `kiwix-serve`, never embedded in the core;
   - unknown licence blocks use until audited;
   - safety-critical (medical/survival) packs must require citations
     and carry an ISO `sourceDate`; guidance over a year old warns;
   - missing checksum warns; malformed checksum errors.
3. **Storage-tier planner** (`plan_storage`) for the research tiers
   Essentials / Balanced / Full, with 15% disk headroom by default,
   low/high estimate totals, fit verdict, largest fitting tier, and
   commercial mode excluding NC packs from totals. Example estimates:
   Balanced ≈ 90–139 GB (fits a 256 GB machine and the Dell's 462 GB
   free); Full ≈ 348–418 GB (does **not** fit the Dell at the high
   estimate once headroom is kept — trim full-Wikipedia/Khan or use an
   external SSD). Sizes are 2026-12-21 planning estimates; verify the
   real pack before any download.
4. **Cited-source / safety gate** (`SAFETY_GATE`,
   `evaluate_safety_gate`, `check_citations`): a model below the
   emergency-eval threshold (default 0.8), or with any fabricated
   citation, drops to **library-search-only** mode; passing models
   answer with citations for medical/survival topics, uncited claims
   are labelled "model opinion - not sourced", and the reference-not-
   advice disclaimer always applies. `check_citations` flags claimed
   sources the retriever never actually read.

## CLI

```text
python swarm-history/offline_packs.py catalogue [--tier balanced]
python swarm-history/offline_packs.py plan --free-gb 462 --tier balanced
python swarm-history/offline_packs.py plan --free-gb 512 --tier full --commercial
python swarm-history/offline_packs.py validate my-manifest.json [--commercial]
python swarm-history/offline_packs.py gate --score 0.9 --fabricated-citations 0
```

All commands print JSON; exit code is non-zero when validation fails,
the tier does not fit, or the safety gate fails.

## Deliberately not in this slice

- No downloads, no kiwix-serve process management, no RAG/index, no
  installer/USB sneakernet pack builder, no auth/pairing changes.
- The planning catalogue above still has null checksums (estimates);
  the small Essentials slice below has real ones. Larger packs still
  need a size report and a go-ahead before downloading.
- Eval threshold 0.8 is a placeholder default until the emergency
  question set exists; it is config, not a safety claim.

## Next slices (queued)

1. Emergency safety-eval question set + runner feeding the gate.
2. Grow the Essentials slice pack by pack (sizes reported first):
   medicine mini ZIM (~166 MB), Wikivoyage Europe nopic (~85 MB),
   survival library and a local model are all deferred, not fetched.
3. Offline-mode proof: swarm + dashboard + ledger with networking
   disabled, accidental network calls documented.
4. USB sneakernet update pack (manifest + checksums + signatures).


## Slice 2 (2026-12-21): Essentials manifest with real checksums

`swarm-history/offline-essentials-manifest.json` is a small, real
Essentials proof slice: every `sha256`/`sizeBytes` was recorded from
the actual artefact after a HEAD size check. Total download
**38,755,637 bytes (38.76 MB)**; artefacts are not committed to the
repo. No non-commercial content is included, so the slice also passes
`--commercial` validation; the one copyleft item (kiwix-tools,
GPL-3.0) is a separate service, laid out under `services/`.

| Pack | Bytes | Licence |
|---|---:|---|
| kiwix-tools 3.8.2 linux-x86_64 tar.gz | 21,661,067 | GPL-3.0, separate service |
| NHS Medicines A to Z ZIM 2026-09b (safety-critical, citations required, source date 2026-09-18) | 15,322,705 | Open Government Licence, attribution, no endorsement |
| GeoNames Ireland gazetteer IE.zip | 818,843 | CC BY 4.0, attribution; upstream rebuilds daily, so the checksum pins the 2026-12-21 artefact |
| Project Gutenberg #1342 plain text | 738,046 | Public domain (USA); check local law/PG terms before commercial redistribution |
| Natural Earth 110m countries | 214,976 | Public domain |

`swarm-history/offline_packaging.py` packages a manifest:

```text
python swarm-history/offline_packaging.py plan --dry-run
python swarm-history/offline_packaging.py build --from-cache DIR --out DIR
python swarm-history/offline_packaging.py build --fetch --out DIR [--commercial]
```

`plan` is always a dry run: it validates, totals exact bytes and
shows the layout, writing and downloading nothing. `build` only
places artefacts whose size and SHA-256 match the manifest (a
mismatch blocks the build and cleans up staging - re-record a
mutable upstream file deliberately, never force it), refuses totals
over `--max-download-mb` (default 100) before fetching (the cap applies to downloads only, not cache copies; fetches also abort mid-stream past the manifest size), refuses an `--out` that already exists rather than deleting anything, rejects duplicate layout paths, and writes
`manifest.json`, `SHA256SUMS` and `ATTRIBUTION.txt` beside
`services/` (GPL) and `content/zim|library|maps/`. Builds stage in a
private unique sibling directory, but the layout itself is built in a
child with ordinary `mkdir` permissions and that child is renamed into
place, so the published package honours the builder's umask instead of
being owner-only on filesystems that preserve Unix modes. Staging is
cleaned up on failure and on interruption (Ctrl+C propagates, it is not
swallowed), so a cancelled build leaves no partial package behind and a
retry starts clean; cleanup never deletes an already-published output.
