"""Download the latest TS/TR of every Release from the 3GPP FTP.

usage: python tools/download_specs.py [--dry-run] [--dest DIR]
                                      [--specs 38.321 ...]
                                      [--tiers core cross_wg ...]
                                      [--releases 15 19]
                                      [--config data/sources.json]

For each spec in data/recommended_specs.json and each Release
(first_release up to the newest one on the server) the file listed
by the first source of data/sources.json that answers is fetched
when it is not in the destination yet. The server URLs, the
User-Agent, the timeout, the retries and the delay all live in that
JSON file. Each zip is extracted and then deleted. A zip holding one
file is extracted into the destination, any other zip (a TS split
into several docx) into DEST/<file stem>/. Zips inside a zip are
skipped.
"""
from __future__ import annotations

import argparse
import io
import json
import re
import sys
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC_LIST = ROOT / "data" / "recommended_specs.json"
SOURCES = ROOT / "data" / "sources.json"
DEFAULT_DEST = ROOT / "TS_docx"
FILE_RE = re.compile(r'href="[^"]*/(\d{5}(?:-\d+)?-[0-9a-z]{3})\.zip"')


@dataclass(frozen=True)
class Source:
    name: str
    listing_url: str  # {release} {series}
    file_url: str     # {release} {series} {stem}


@dataclass(frozen=True)
class Config:
    sources: list[Source]
    first_release: int = 15
    # the server answers 403 to the default urllib/curl User-Agent
    user_agent: str = "Mozilla/5.0 (Macintosh) AppleWebKit/537.36 Chrome/120 Safari/537.36"
    timeout: float = 120
    retries: int = 3
    delay: float = 0.5


def load_config(path: Path = SOURCES) -> Config:
    """Read and check the access settings (see data/sources.json)."""
    try:
        data = json.loads(path.read_text("utf-8"))
        req = data.get("request", {})
        sources = [Source(s["name"], s["listing_url"], s["file_url"])
                   for s in data["sources"]]
        cfg = Config(sources, int(data.get("first_release", 15)),
                     str(req.get("user_agent", Config.user_agent)),
                     float(req.get("timeout", Config.timeout)),
                     int(req.get("retries", Config.retries)),
                     float(req.get("delay", Config.delay)))
        for src in sources:
            src.listing_url.format(release=15, series="38")
            src.file_url.format(release=15, series="38", stem="x")
    except (OSError, ValueError, KeyError, IndexError, TypeError,
            AttributeError) as e:
        raise SystemExit(f"bad source settings {path}: {e!r}")
    if not sources:
        raise SystemExit(f"no source in {path}")
    return cfg


def load_specs(tiers: list[str] | None = None) -> list[str]:
    data = json.loads(SPEC_LIST.read_text("utf-8"))
    specs: list[str] = []
    for tier, body in data.items():
        if tiers and tier not in tiers:
            continue
        specs += [s for s in body["specs"] if s not in specs]
    return specs


def spec_prefix(spec: str) -> str:
    """'38.101-1' -> '38101-1', '38.211' -> '38211'."""
    number, _, part = spec.partition("-")
    return number.replace(".", "") + (f"-{part}" if part else "")


def version_of(stem: str) -> str:
    """'38211-j50' -> '19.5.0' (each field is one base-36 digit)."""
    major, minor, patch = (int(c, 36) for c in stem[-3:])
    return f"{major}.{minor}.{patch}"


def parse_listing(html: str) -> dict[str, str]:
    """Return {spec prefix: file stem} of one directory listing."""
    found: dict[str, str] = {}
    for stem in FILE_RE.findall(html):
        found[stem.rsplit("-", 1)[0]] = stem
    return found


def missing(wanted: dict[str, str], dest: Path) -> dict[str, str]:
    have = {p.stem.lower() for p in dest.glob("*.doc*")}
    have |= {p.name.lower() for p in dest.iterdir() if p.is_dir()}
    return {k: v for k, v in wanted.items() if v.lower() not in have}


def fetch(url: str, cfg: Config) -> bytes:
    for attempt in range(cfg.retries):
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": cfg.user_agent})
            with urllib.request.urlopen(req, timeout=cfg.timeout) as res:
                return res.read()
        except (urllib.error.URLError, TimeoutError) as e:
            client_error = isinstance(e, urllib.error.HTTPError) and e.code < 500
            if client_error or attempt == cfg.retries - 1:
                raise
            time.sleep(2 * (attempt + 1))
    raise AssertionError("unreachable")


def listing(release: int, series: str,
            cfg: Config) -> dict[str, tuple[str, Source]]:
    """Return {spec prefix: (file stem, source)} from the first source
    that has the directory. A source that fails is skipped."""
    err: Exception | None = None
    for src in cfg.sources:
        url = src.listing_url.format(release=release, series=series)
        try:
            found = parse_listing(fetch(url, cfg).decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            # a directory that does not exist is answered with 403
            if e.code not in (403, 404):
                err = e
        except (urllib.error.URLError, TimeoutError) as e:
            err = e
        else:
            if found:
                return {k: (v, src) for k, v in found.items()}
    if err is not None:
        raise err
    return {}


def latest_release(cfg: Config) -> int:
    release = cfg.first_release
    if not listing(release, "38", cfg):
        raise SystemExit("cannot read the 3GPP FTP listing (blocked?)")
    while listing(release + 1, "38", cfg):
        release += 1
    return release


def unzip(zf: zipfile.ZipFile, out: Path, root: Path) -> list[str]:
    """Extract flat (names only, no zip slip); nested zips are skipped
    (e.g. the 28k band combination JSON files of TS 38.101)."""
    names: list[str] = []
    bad = zf.testzip()
    if bad:
        raise zipfile.BadZipFile(f"corrupt member: {bad}")
    for info in zf.infolist():
        name = Path(info.filename).name
        if info.is_dir() or not name:
            continue
        if name.lower().endswith(".zip"):
            continue
        out.mkdir(parents=True, exist_ok=True)
        (out / name).write_bytes(zf.read(info))
        names.append(str((out / name).relative_to(root)))
    return names


def extract(data: bytes, stem: str, dest: Path) -> list[str]:
    """Extract the zip data (one file -> dest, else dest/stem/)."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        members = [Path(i.filename).name for i in zf.infolist()
                   if not i.is_dir() and not i.filename.lower().endswith(".zip")]
        flat = len(members) == 1 and Path(members[0]).stem.lower() == stem.lower()
        return unzip(zf, dest if flat else dest / stem, dest)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--dest", type=Path, default=DEFAULT_DEST)
    ap.add_argument("--specs", nargs="+", help="e.g. 38.321 (default: all)")
    ap.add_argument("--tiers", nargs="+", help="tier names in the JSON")
    ap.add_argument("--releases", nargs=2, type=int, metavar=("FIRST", "LAST"),
                    help="Release range (default: first_release..newest)")
    ap.add_argument("--config", type=Path, default=SOURCES,
                    help="access settings JSON (default: data/sources.json)")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    specs = args.specs or load_specs(args.tiers)
    args.dest.mkdir(parents=True, exist_ok=True)
    top = latest_release(cfg)
    print(f"newest release on the server: Rel-{top}")
    first, last = args.releases or (cfg.first_release, top)
    last = min(last, top)

    todo: list[tuple[int, str, str, Source]] = []
    absent: list[str] = []
    for release in range(first, last + 1):
        series_list = sorted({s.split(".")[0] for s in specs})
        found: dict[str, tuple[str, Source]] = {}
        for series in series_list:
            found.update(listing(release, series, cfg))
        wanted: dict[str, str] = {}
        sources: dict[str, Source] = {}
        for spec in specs:
            prefix = spec_prefix(spec)
            if prefix in found:
                wanted[prefix], sources[prefix] = found[prefix]
            else:
                absent.append(f"Rel-{release} {spec}")
        for prefix, stem in missing(wanted, args.dest).items():
            todo.append((release, prefix, stem, sources[prefix]))
        print(f"Rel-{release}: {len(wanted)} files, "
              f"{sum(1 for t in todo if t[0] == release)} to download")

    failed: list[str] = []
    for i, (release, prefix, stem, src) in enumerate(todo, 1):
        label = f"[{i}/{len(todo)}] Rel-{release} {stem} (V{version_of(stem)})"
        if args.dry_run:
            print(f"{label} <- {src.name}")
            continue
        url = src.file_url.format(release=release, series=prefix[:2], stem=stem)
        try:
            names = extract(fetch(url, cfg), stem, args.dest)
        except (urllib.error.URLError, zipfile.BadZipFile, TimeoutError) as e:
            print(f"{label} FAILED: {e}")
            failed.append(stem)
            continue
        print(f"{label} -> {', '.join(names)}")
        time.sleep(cfg.delay)

    verb = "to download" if args.dry_run else "downloaded"
    print(f"done: {len(todo) - len(failed)} {verb}, "
          f"{len(failed)} failed, {len(absent)} not on the server")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
