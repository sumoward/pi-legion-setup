"""Offline Essentials packaging: dry-run plan, verified fetch, USB layout.

Slice 2 of docs/OFFLINE-BUILD.md. Consumes a real-checksum manifest
(default: offline-essentials-manifest.json beside this file) and:

- ``plan`` (the default, and what ``--dry-run`` forces): validates the
  manifest, reports exact byte totals and the target layout, and writes
  NOTHING and downloads NOTHING. This is the mode to run first, always.
- ``build --from-cache DIR --out DIR``: copies artefacts already in a
  local cache into the layout, but only after each file's SHA-256 and
  size match the manifest. A mismatch (e.g. a daily-rebuilt upstream
  file such as GeoNames IE.zip) blocks the build; re-record the
  manifest deliberately instead of forcing it.
- ``build --fetch --out DIR``: downloads each artefact over https,
  refusing up front when the manifest total exceeds
  ``--max-download-mb`` (default 100), then verifies size + SHA-256
  before anything is placed in the layout.

Licence rules come from offline_packs.validate_manifest: non-commercial
packs are flagged for personal builds and are an error with
``--commercial``; copyleft packs (kiwix-tools, GPL-3.0) must declare
separateService and are laid out under ``services/``, apart from core
content, with their licence noted in ATTRIBUTION.txt.

Layout produced by a real build::

    <out>/manifest.json  SHA256SUMS  ATTRIBUTION.txt
    <out>/services/<copyleft service artefacts>
    <out>/content/zim/<*.zim>  content/library/  content/maps/

Stdlib only. Tests inject a fake fetcher; no test touches the network.
"""

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import offline_packs as op  # noqa: E402

DEFAULT_MANIFEST = (Path(__file__).resolve().parent
                    / "offline-essentials-manifest.json")
DEFAULT_MAX_DOWNLOAD_MB = 100


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def layout_dir(pack):
    """Relative layout directory for a pack; GPL services stay separate."""
    if pack.get("licenceClass") == "copyleft" and pack.get("kind") == "service":
        return "services"
    if pack.get("kind") == "kiwix-zim":
        return "content/zim"
    if pack.get("kind") == "maps":
        return "content/maps"
    return "content/library"


def load_manifest(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def plan(manifest, commercial=False, max_download_mb=DEFAULT_MAX_DOWNLOAD_MB,
         enforce_cap=True):
    """Dry-run plan: validate, total exact bytes, describe the layout.

    Pure: no filesystem writes, no network. ``ok`` is False when the
    manifest fails validation, any pack lacks a recorded checksum /
    sizeBytes / filename, or the total exceeds the download cap.
    """
    validation = op.validate_manifest(manifest, commercial=commercial)
    errors = list(validation["errors"])
    entries, total = [], 0
    for pack in manifest.get("packs", []):
        size = pack.get("sizeBytes")
        if not pack.get("sha256"):
            errors.append("pack %s: no recorded sha256; packaging "
                          "requires a checksum from the actual artefact"
                          % pack.get("id"))
        if not isinstance(size, int) or size <= 0:
            errors.append("pack %s: no exact sizeBytes recorded"
                          % pack.get("id"))
            size = 0
        if not pack.get("filename"):
            errors.append("pack %s: no filename recorded" % pack.get("id"))
        total += size
        entries.append({
            "id": pack.get("id"), "filename": pack.get("filename"),
            "sizeBytes": size, "sha256": pack.get("sha256"),
            "licence": pack.get("licence"),
            "licenceClass": pack.get("licenceClass"),
            "separateService": bool(pack.get("separateService")),
            "mutableUrl": bool(pack.get("mutableUrl")),
            "downloadUrl": pack.get("downloadUrl"),
            "layoutPath": "%s/%s" % (layout_dir(pack),
                                     pack.get("filename")),
        })
    seen_paths = set()
    for entry in entries:
        if entry["layoutPath"] in seen_paths:
            errors.append("duplicate layout path %s: packs would "
                          "overwrite each other" % entry["layoutPath"])
        seen_paths.add(entry["layoutPath"])
    cap_bytes = int(max_download_mb * 1000 * 1000)
    if enforce_cap and total > cap_bytes:
        errors.append("total %d bytes exceeds download cap %d bytes "
                      "(--max-download-mb %s); report the size and get "
                      "a go-ahead before raising it"
                      % (total, cap_bytes, max_download_mb))
    return {"ok": not errors, "dryRun": True, "commercial": commercial,
            "manifest": manifest.get("name"),
            "version": manifest.get("version"),
            "totalBytes": total,
            "totalMb": round(total / 1000 / 1000, 2),
            "maxDownloadMb": max_download_mb,
            "errors": errors, "warnings": validation["warnings"],
            "packs": entries,
            "note": ("Dry run: nothing downloaded, nothing written. "
                     "Re-run with build --fetch or build --from-cache "
                     "to produce the layout.")}


def verify_file(path, pack):
    """(ok, reason) for a local artefact against its manifest entry."""
    path = Path(path)
    if not path.is_file():
        return False, "missing: %s" % path
    actual_size = path.stat().st_size
    if actual_size != pack.get("sizeBytes"):
        return False, ("size mismatch for %s: manifest %s bytes, file "
                       "%d bytes (mutable upstream? re-record the "
                       "manifest, do not force it)"
                       % (pack["id"], pack.get("sizeBytes"), actual_size))
    actual_sha = sha256_file(path)
    if actual_sha != pack.get("sha256"):
        return False, ("sha256 mismatch for %s: manifest %s, file %s"
                       % (pack["id"], pack.get("sha256"), actual_sha))
    return True, "ok"


def _default_fetcher(url, dest, max_bytes=None):
    """Stream a download, aborting as soon as it exceeds max_bytes."""
    request = urllib.request.Request(
        url, headers={"User-Agent": "pi-swarm-offline-packaging"})
    with urllib.request.urlopen(request, timeout=120) as response:
        declared = response.headers.get("Content-Length")
        if max_bytes is not None and declared and declared.isdigit() \
                and int(declared) > max_bytes:
            raise ValueError("download %s declares %s bytes, over the "
                             "%d-byte manifest size; refusing"
                             % (url, declared, max_bytes))
        written = 0
        with open(dest, "wb") as fh:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if max_bytes is not None and written > max_bytes:
                    raise ValueError(
                        "download %s exceeded the %d-byte manifest "
                        "size; aborted" % (url, max_bytes))
                fh.write(chunk)


def build(manifest, out_dir, cache_dir=None, fetch=False,
          commercial=False, max_download_mb=DEFAULT_MAX_DOWNLOAD_MB,
          fetcher=None):
    """Produce the layout under out_dir from verified artefacts only."""
    planned = plan(manifest, commercial=commercial,
                   max_download_mb=max_download_mb, enforce_cap=fetch)
    if not planned["ok"]:
        return dict(planned, dryRun=False, built=False)
    if not fetch and cache_dir is None:
        return dict(planned, dryRun=False, built=False, errors=[
            "build needs --fetch or --from-cache DIR; refusing to "
            "guess a source"])
    out_dir = Path(out_dir)
    if out_dir.exists():
        return dict(planned, dryRun=False, built=False, errors=[
            "output %s already exists; refusing to delete or replace "
            "it - choose a new --out" % out_dir])
    out_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(
        prefix=out_dir.name + ".staging-", dir=str(out_dir.parent)))
    try:
        # mkdtemp is deliberately private (mode 0700). Build the
        # publishable layout in a child created with ordinary mkdir
        # permissions, so renaming it into place honours the caller's
        # umask instead of publishing an owner-only USB package that
        # a recipient with a different user ID cannot traverse.
        package = staging / "package"
        package.mkdir()
        for pack in manifest["packs"]:
            dest = package / layout_dir(pack) / pack["filename"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            if fetch:
                if not pack.get("downloadUrl"):
                    raise ValueError("pack %s has no downloadUrl"
                                     % pack["id"])
                (fetcher or _default_fetcher)(pack["downloadUrl"], dest,
                                         max_bytes=pack["sizeBytes"])
            else:
                source = Path(cache_dir) / pack["filename"]
                if source.is_file():
                    shutil.copyfile(source, dest)
            ok, reason = verify_file(dest, pack)
            if not ok:
                raise ValueError(reason)
        (package / "manifest.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        (package / "SHA256SUMS").write_text("".join(
            "%s  %s/%s\n" % (p["sha256"], layout_dir(p), p["filename"])
            for p in manifest["packs"]), encoding="utf-8")
        lines = ["Offline Essentials pack - licences and attribution", ""]
        for pack in manifest["packs"]:
            lines.append("%s (%s)" % (pack["id"], pack["filename"]))
            lines.append("  licence: %s" % pack["licence"])
            if pack.get("separateService"):
                lines.append("  separate service: run/serve via its own "
                             "process; do not embed in the core")
            if pack.get("attribution"):
                lines.append("  %s" % pack["attribution"])
            lines.append("")
        lines.append(op.SAFETY_GATE["disclaimer"])
        (package / "ATTRIBUTION.txt").write_text(
            "\n".join(lines) + "\n", encoding="utf-8")
        package.rename(out_dir)
    except Exception as exc:  # never leave a half-built pack behind
        return dict(planned, dryRun=False, built=False,
                    errors=[str(exc)])
    finally:
        # Runs on success (removing the now-empty private wrapper),
        # on ordinary errors, and on KeyboardInterrupt/SystemExit,
        # which are not caught above and so propagate unswallowed
        # after cleanup. A published package has already been
        # renamed out of staging, so this can never delete it; a
        # cancelled build leaves nothing for a retry to trip over.
        shutil.rmtree(staging, ignore_errors=True)
    return dict(planned, dryRun=False, built=True, out=str(out_dir))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("plan", "build"):
        p = sub.add_parser(name)
        p.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
        p.add_argument("--commercial", action="store_true")
        p.add_argument("--max-download-mb", type=float,
                       default=DEFAULT_MAX_DOWNLOAD_MB)
        if name == "plan":
            p.add_argument("--dry-run", action="store_true",
                           help="accepted for clarity; plan is always "
                                "a dry run")
        else:
            p.add_argument("--out", required=True)
            p.add_argument("--from-cache")
            p.add_argument("--fetch", action="store_true")
            p.add_argument("--dry-run", action="store_true",
                           help="print the plan and write nothing")
    args = parser.parse_args(argv)
    manifest = load_manifest(args.manifest)
    if args.command == "plan" or args.dry_run:
        result = plan(manifest, commercial=args.commercial,
                      max_download_mb=args.max_download_mb)
    else:
        result = build(manifest, args.out, cache_dir=args.from_cache,
                       fetch=args.fetch, commercial=args.commercial,
                       max_download_mb=args.max_download_mb)
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] and result.get("built", True) else 1


if __name__ == "__main__":
    sys.exit(main())
