# Offline build slice 1: pack manifest, validator, storage planner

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
- No real checksums yet: they can only come from downloaded artefacts,
  which need Brian's go-ahead per pack (sizes above are honest up
  front, per the track doc).
- Eval threshold 0.8 is a placeholder default until the emergency
  question set exists; it is config, not a safety claim.

## Next slices (queued)

1. Emergency safety-eval question set + runner feeding the gate.
2. kiwix-serve as a separate GPL service + small starter ZIM pack,
   checksums recorded in a real manifest.
3. Offline-mode proof: swarm + dashboard + ledger with networking
   disabled, accidental network calls documented.
4. USB sneakernet update pack (manifest + checksums + signatures).
