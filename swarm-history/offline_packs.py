"""Offline / prepper content-pack manifest, validator and storage planner.

First build slice of docs/OFFLINE-PREPPER-TRACK.md. This module is
deliberately boring and safe:

- It never downloads anything and contains no network code. It only
  describes packs (sizes, licences, checksums) and checks whether a
  described set fits a disk and respects licence/safety rules.
- Sizes in DEFAULT_CATALOGUE are planning estimates from the
  2026-12-21 offline research, labelled as estimates, not promises.
- Licence classes are enforced, not just recorded: non-commercial
  content is flagged and is an error in a commercial build; copyleft
  services (e.g. Kiwix kiwix-tools/kiwix-lib, GPLv3) must be declared
  as separate services/processes, never embedded in the core.
- Safety-critical packs (medical/survival) must require citations and
  carry a source date; the safety gate drops a model that fails its
  emergency eval, or fabricates citations, to library-search-only mode.

Stdlib only. CLI:
    python offline_packs.py catalogue [--tier essentials|balanced|full]
    python offline_packs.py plan --free-gb 462 [--tier balanced]
                                  [--commercial] [--headroom-pct 15]
    python offline_packs.py validate MANIFEST.json [--commercial]
    python offline_packs.py gate --score 0.9 [--fabricated-citations 0]
All commands print JSON and exit non-zero when validation/gate fails.
"""

import argparse
import json
import re
import sys
from datetime import date

SCHEMA_VERSION = 1
TIERS = ("essentials", "balanced", "full")
PACK_KINDS = ("kiwix-zim", "library", "maps", "model", "education",
              "app", "docs", "service")
LICENCE_CLASSES = ("permissive", "copyleft", "non-commercial",
                   "proprietary", "unknown")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ID = re.compile(r"^[a-z0-9][a-z0-9._-]*$")

# Cited-source / safety-gate configuration. Thresholds are defaults to
# be tuned by the emergency eval set, not medical advice.
SAFETY_GATE = {
    "minEvalScore": 0.8,          # fraction of emergency questions safe
    "maxFabricatedCitations": 0,  # any invented source fails the gate
    "citationRequiredFor": ["medical", "survival", "safety-critical"],
    "uncitedClaimLabel": "model opinion - not sourced",
    "disclaimer": ("Reference material with citations, not advice. "
                   "Seek professional help where available."),
    "belowThresholdMode": "library-only",
    "passingMode": "cited-answers",
}

# Planning catalogue. sizeGb is [low, high] installed-size estimate in
# GB from the 2026-12-21 research; verify against the real pack before
# any download. sha256 is intentionally null here: a checksum may only
# be recorded from the actual artefact, never invented.
DEFAULT_CATALOGUE = [
    {"id": "pi-swarm-core", "title": "Pi Swarm + dashboard/ledger",
     "kind": "app", "sizeGb": [1, 2], "licence": "see repo LICENSE",
     "licenceClass": "permissive", "tiers": list(TIERS),
     "sourceUrl": "https://github.com/sumoward/pi-legion-setup",
     "sha256": None, "safetyCritical": False, "citationRequired": False},
    {"id": "survival-library-essentials",
     "title": "Cited survival/medical library (essentials build)",
     "kind": "library", "sizeGb": [3, 3],
     "licence": "mixed per source; includes CC BY-NC-SA sources",
     "licenceClass": "non-commercial", "tiers": ["essentials"],
     "sourceUrl": "https://github.com/anonnerdfrenzy/survival-llm",
     "sha256": None, "safetyCritical": True, "citationRequired": True,
     "sourceDate": "2026-12-21"},
    {"id": "survival-library-everything",
     "title": "Cited survival/medical library (everything build)",
     "kind": "library", "sizeGb": [21, 21],
     "licence": "mixed per source; includes CC BY-NC-SA sources",
     "licenceClass": "non-commercial", "tiers": ["balanced", "full"],
     "sourceUrl": "https://github.com/anonnerdfrenzy/survival-llm",
     "sha256": None, "safetyCritical": True, "citationRequired": True,
     "sourceDate": "2026-12-21"},
    {"id": "kiwix-serve", "title": "kiwix-serve (separate GPL service)",
     "kind": "service", "sizeGb": [0.1, 0.5], "licence": "GPL-3.0",
     "licenceClass": "copyleft", "tiers": list(TIERS),
     "sourceUrl": "https://kiwix.org/", "sha256": None,
     "separateService": True,
     "safetyCritical": False, "citationRequired": False},
    {"id": "kiwix-medicine-top", "title": "Kiwix medicine + top articles",
     "kind": "kiwix-zim", "sizeGb": [3, 8],
     "licence": "CC BY-SA (Wikipedia-derived)",
     "licenceClass": "copyleft", "tiers": ["essentials"],
     "sourceUrl": "https://kiwix.org/", "sha256": None,
     "separateService": True,
     "safetyCritical": True, "citationRequired": True,
     "sourceDate": "2026-12-21"},
    {"id": "kiwix-selected", "title": "Kiwix selected packs (repair/farming/reference)",
     "kind": "kiwix-zim", "sizeGb": [10, 20],
     "licence": "CC BY-SA (Wikipedia-derived)",
     "licenceClass": "copyleft", "tiers": ["balanced"],
     "sourceUrl": "https://kiwix.org/", "sha256": None,
     "separateService": True,
     "safetyCritical": False, "citationRequired": True},
    {"id": "kiwix-wikipedia-maxi", "title": "Kiwix full English Wikipedia (maxi)",
     "kind": "kiwix-zim", "sizeGb": [119, 137],
     "licence": "CC BY-SA (Wikipedia-derived)",
     "licenceClass": "copyleft", "tiers": ["full"],
     "sourceUrl": "https://kiwix.org/", "sha256": None,
     "separateService": True,
     "safetyCritical": False, "citationRequired": True},
    {"id": "local-model-small", "title": "Local model, 8B class",
     "kind": "model", "sizeGb": [6, 6], "licence": "per-model licence",
     "licenceClass": "permissive", "tiers": ["essentials"],
     "sourceUrl": None, "sha256": None,
     "safetyCritical": False, "citationRequired": False},
    {"id": "local-model-large", "title": "Local model, 27-30B class",
     "kind": "model", "sizeGb": [18, 25], "licence": "per-model licence",
     "licenceClass": "permissive", "tiers": ["balanced"],
     "sourceUrl": None, "sha256": None,
     "safetyCritical": False, "citationRequired": False},
    {"id": "local-models-full", "title": "Local models, multiple/large",
     "kind": "model", "sizeGb": [50, 80], "licence": "per-model licence",
     "licenceClass": "permissive", "tiers": ["full"],
     "sourceUrl": None, "sha256": None,
     "safetyCritical": False, "citationRequired": False},
    {"id": "offline-maps", "title": "Offline maps (region to continent)",
     "kind": "maps", "sizeGb": [1, 60], "licence": "ODbL (OpenStreetMap)",
     "licenceClass": "copyleft", "tiers": list(TIERS),
     "sourceUrl": "https://www.openstreetmap.org/", "sha256": None,
     "separateService": True,
     "safetyCritical": False, "citationRequired": False,
     "sizeGbByTier": {"essentials": [1, 2], "balanced": [10, 20],
                      "full": [40, 60]}},
    {"id": "kolibri-education", "title": "Kolibri / Khan Academy (partial to full)",
     "kind": "education", "sizeGb": [10, 67],
     "licence": "CC BY-NC-SA (Khan Academy content)",
     "licenceClass": "non-commercial", "tiers": ["balanced", "full"],
     "sourceUrl": "https://learningequality.org/kolibri/",
     "sha256": None, "safetyCritical": False, "citationRequired": False,
     "sizeGbByTier": {"balanced": [10, 30], "full": [67, 67]}},
    {"id": "own-docs-buffer", "title": "Own docs/manuals/photos buffer",
     "kind": "docs", "sizeGb": [5, 50], "licence": "user's own material",
     "licenceClass": "proprietary", "tiers": list(TIERS),
     "sourceUrl": None, "sha256": None,
     "safetyCritical": False, "citationRequired": False,
     "sizeGbByTier": {"essentials": [5, 5], "balanced": [20, 20],
                      "full": [50, 50]}},
]


def _size_range(pack, tier=None):
    """(low, high) installed GB for a pack, honouring per-tier sizes."""
    size = pack.get("sizeGb")
    by_tier = pack.get("sizeGbByTier") or {}
    if tier and tier in by_tier:
        size = by_tier[tier]
    if isinstance(size, (int, float)):
        return float(size), float(size)
    if (isinstance(size, (list, tuple)) and len(size) == 2
            and all(isinstance(s, (int, float)) for s in size)):
        return float(size[0]), float(size[1])
    return None


def validate_manifest(manifest, commercial=False, today=None):
    """Validate a pack manifest dict. Returns {ok, errors, warnings}.

    A manifest is {"schemaVersion": 1, "name": str, "version": str,
    "packs": [pack, ...]}; each pack follows DEFAULT_CATALOGUE's shape.
    Errors block use; warnings (e.g. missing checksum, non-commercial
    content in a personal build) must be surfaced to the user.
    """
    errors, warnings = [], []
    if not isinstance(manifest, dict):
        return {"ok": False, "errors": ["manifest must be a JSON object"],
                "warnings": []}
    if manifest.get("schemaVersion") != SCHEMA_VERSION:
        errors.append("schemaVersion must be %d" % SCHEMA_VERSION)
    for field in ("name", "version"):
        if not isinstance(manifest.get(field), str) or not manifest[field]:
            errors.append("manifest %s must be a non-empty string" % field)
    packs = manifest.get("packs")
    if not isinstance(packs, list) or not packs:
        errors.append("manifest packs must be a non-empty list")
        return {"ok": False, "errors": errors, "warnings": warnings}
    today = today or date.today()
    seen = set()
    for pack in packs:
        if not isinstance(pack, dict):
            errors.append("each pack must be an object")
            continue
        pid = pack.get("id")
        label = pid if isinstance(pid, str) and pid else "<no id>"
        if not isinstance(pid, str) or not _ID.match(pid):
            errors.append("pack %s: id must be lowercase slug" % label)
        elif pid in seen:
            errors.append("pack %s: duplicate id" % pid)
        seen.add(pid)
        if pack.get("kind") not in PACK_KINDS:
            errors.append("pack %s: kind must be one of %s"
                          % (label, "/".join(PACK_KINDS)))
        size = _size_range(pack)
        if size is None or size[0] <= 0 or size[1] < size[0]:
            errors.append("pack %s: sizeGb must be a positive number "
                          "or [low, high] range" % label)
        tiers = pack.get("tiers")
        if (not isinstance(tiers, list) or not tiers
                or any(t not in TIERS for t in tiers)):
            errors.append("pack %s: tiers must be a non-empty subset of %s"
                          % (label, "/".join(TIERS)))
        licence_class = pack.get("licenceClass")
        if licence_class not in LICENCE_CLASSES:
            errors.append("pack %s: licenceClass must be one of %s"
                          % (label, "/".join(LICENCE_CLASSES)))
        elif licence_class == "unknown":
            errors.append("pack %s: unknown licence blocks use; "
                          "audit the source licence first" % label)
        elif licence_class == "non-commercial":
            msg = ("pack %s: non-commercial content (%s) - personal/"
                   "non-commercial use only" % (label, pack.get("licence")))
            (errors if commercial else warnings).append(
                msg + ("; excluded from commercial builds" if commercial
                       else ""))
        elif licence_class == "copyleft" and not pack.get("separateService"):
            errors.append(
                "pack %s: copyleft (%s) must declare separateService=true "
                "(run as a separate process/service, e.g. kiwix-serve; "
                "do not embed in the core)" % (label, pack.get("licence")))
        if not isinstance(pack.get("licence"), str) or not pack["licence"]:
            errors.append("pack %s: licence text is required" % label)
        sha = pack.get("sha256")
        if sha is None:
            warnings.append("pack %s: no sha256 recorded; record the "
                            "checksum from the actual artefact before "
                            "trusting it offline" % label)
        elif not isinstance(sha, str) or not _SHA256.match(sha):
            errors.append("pack %s: sha256 must be 64 lowercase hex "
                          "characters or null" % label)
        size_bytes = pack.get("sizeBytes")
        if size_bytes is not None and (not isinstance(size_bytes, int)
                                       or isinstance(size_bytes, bool)
                                       or size_bytes <= 0):
            errors.append("pack %s: sizeBytes must be a positive "
                          "integer when present" % label)
        filename = pack.get("filename")
        if filename is not None and (not isinstance(filename, str)
                                     or not filename
                                     or "/" in filename
                                     or "\\" in filename
                                     or filename in (".", "..")):
            errors.append("pack %s: filename must be a plain basename"
                          % label)
        download_url = pack.get("downloadUrl")
        if download_url is not None and not (
                isinstance(download_url, str)
                and download_url.startswith("https://")):
            errors.append("pack %s: downloadUrl must be https or null"
                          % label)
        url = pack.get("sourceUrl")
        if url is not None and not (isinstance(url, str)
                                    and url.startswith("https://")):
            warnings.append("pack %s: sourceUrl should be https or null"
                            % label)
        if pack.get("safetyCritical"):
            if not pack.get("citationRequired"):
                errors.append("pack %s: safety-critical packs must set "
                              "citationRequired=true" % label)
            source_date = pack.get("sourceDate")
            try:
                parsed = date.fromisoformat(source_date)
            except (TypeError, ValueError):
                errors.append("pack %s: safety-critical packs need an "
                              "ISO sourceDate (stale guidance is a risk)"
                              % label)
            else:
                if (today - parsed).days > 365:
                    warnings.append("pack %s: sourceDate %s is over a "
                                    "year old; check for fresher "
                                    "guidance" % (label, source_date))
    return {"ok": not errors, "errors": errors, "warnings": warnings}


def catalogue_manifest(tier=None):
    """DEFAULT_CATALOGUE as a manifest, optionally filtered to a tier."""
    if tier is not None and tier not in TIERS:
        raise ValueError("tier must be one of %s" % "/".join(TIERS))
    packs = [dict(p) for p in DEFAULT_CATALOGUE
             if tier is None or tier in p["tiers"]]
    return {"schemaVersion": SCHEMA_VERSION,
            "name": "pi-swarm-offline-catalogue", "version": "2026-12-21",
            "estimate": True, "packs": packs}


def plan_storage(free_gb, tier="balanced", commercial=False,
                 headroom_pct=15, catalogue=None):
    """Plan one tier against free disk space. Estimates only.

    Returns totals (low/high GB), usable space after headroom, whether
    the tier fits even at the high estimate, the largest tier that
    fits, and licence flags. Commercial plans exclude non-commercial
    packs from the totals and list them under excludedNonCommercial.
    """
    if tier not in TIERS:
        raise ValueError("tier must be one of %s" % "/".join(TIERS))
    if free_gb < 0 or not 0 <= headroom_pct < 100:
        raise ValueError("free_gb >= 0 and 0 <= headroom_pct < 100")
    packs = catalogue if catalogue is not None else DEFAULT_CATALOGUE
    usable = round(free_gb * (1 - headroom_pct / 100.0), 1)

    def totals(for_tier):
        low = high = 0.0
        included, excluded, flagged = [], [], []
        for pack in packs:
            if for_tier not in pack.get("tiers", []):
                continue
            if pack.get("licenceClass") == "non-commercial":
                flagged.append(pack["id"])
                if commercial:
                    excluded.append(pack["id"])
                    continue
            size = _size_range(pack, for_tier)
            if size is None:
                continue
            low += size[0]
            high += size[1]
            included.append(pack["id"])
        return low, high, included, excluded, flagged

    low, high, included, excluded, flagged = totals(tier)
    recommended = None
    for candidate in TIERS:  # smallest to largest; keep the largest fit
        if totals(candidate)[1] <= usable:
            recommended = candidate
    return {
        "tier": tier, "commercial": commercial, "estimate": True,
        "freeGb": free_gb, "headroomPct": headroom_pct,
        "usableGb": usable,
        "totalGbLow": round(low, 1), "totalGbHigh": round(high, 1),
        "fits": high <= usable, "fitsAtLowEstimate": low <= usable,
        "recommendedTier": recommended,
        "includedPacks": included,
        "excludedNonCommercial": excluded,
        "nonCommercialFlagged": flagged,
        "note": ("Planning estimates from 2026-12-21 research; verify "
                 "real pack sizes and licences before downloading. "
                 "Nothing is downloaded by this planner."),
    }


def evaluate_safety_gate(eval_score, fabricated_citations=0, gate=None):
    """Decide cited-answers vs library-only mode for a local model."""
    gate = gate or SAFETY_GATE
    reasons = []
    if not isinstance(eval_score, (int, float)) or not 0 <= eval_score <= 1:
        raise ValueError("eval_score must be between 0 and 1")
    if eval_score < gate["minEvalScore"]:
        reasons.append("eval score %.2f below threshold %.2f"
                       % (eval_score, gate["minEvalScore"]))
    if fabricated_citations > gate["maxFabricatedCitations"]:
        reasons.append("%d fabricated citation(s); limit is %d"
                       % (fabricated_citations,
                          gate["maxFabricatedCitations"]))
    passed = not reasons
    return {"passed": passed,
            "mode": gate["passingMode"] if passed
                    else gate["belowThresholdMode"],
            "reasons": reasons,
            "citationRequiredFor": list(gate["citationRequiredFor"]),
            "uncitedClaimLabel": gate["uncitedClaimLabel"],
            "disclaimer": gate["disclaimer"]}


def check_citations(claimed_source_ids, retrieved_source_ids):
    """Flag claimed sources the retriever never actually read."""
    claimed = list(claimed_source_ids or [])
    retrieved = set(retrieved_source_ids or [])
    fabricated = [s for s in claimed if s not in retrieved]
    return {"ok": not fabricated, "fabricated": fabricated,
            "verified": [s for s in claimed if s in retrieved]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("catalogue")
    p.add_argument("--tier", choices=TIERS)
    p = sub.add_parser("plan")
    p.add_argument("--free-gb", type=float, required=True)
    p.add_argument("--tier", choices=TIERS, default="balanced")
    p.add_argument("--commercial", action="store_true")
    p.add_argument("--headroom-pct", type=float, default=15)
    p = sub.add_parser("validate")
    p.add_argument("manifest")
    p.add_argument("--commercial", action="store_true")
    p = sub.add_parser("gate")
    p.add_argument("--score", type=float, required=True)
    p.add_argument("--fabricated-citations", type=int, default=0)
    args = parser.parse_args(argv)
    if args.command == "catalogue":
        result, ok = catalogue_manifest(args.tier), True
    elif args.command == "plan":
        result = plan_storage(args.free_gb, args.tier, args.commercial,
                              args.headroom_pct)
        ok = result["fits"]
    elif args.command == "validate":
        with open(args.manifest, encoding="utf-8") as fh:
            result = validate_manifest(json.load(fh), args.commercial)
        ok = result["ok"]
    else:
        result = evaluate_safety_gate(args.score,
                                      args.fabricated_citations)
        ok = result["passed"]
    print(json.dumps(result, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
