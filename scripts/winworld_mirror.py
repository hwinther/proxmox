#!/usr/bin/env python3
"""
A limited mirror of WinWorld (winworldpc.com) in the software archive (docs/plans/software-archive.md).

Layout, one folder per WinWorld product and release, named by the site's own URL slugs:

  mirror/winworldpc/
    wanted.txt                              what we want (edited by hand)
    catalog.json                            what the site lists for those releases (from `catalog`)
    <product>/<release>/<file>.7z           the download exactly as the site serves it
    <product>/<release>/<file>.7z.json      where it came from and its checksums

Downloads are fetched by a person in a browser (the site has a daily quota and a mirror choice per
download, and robots.txt disallows /download/), into incoming/. This script never downloads a
file and never moves or deletes one itself:

  catalog  read the product and release pages named in wanted.txt and write catalog.json: every
           download with its id, name, version, language, architecture, media, size and the
           checksum the site publishes. Honours robots.txt and waits between pages.
  import   match the .7z files in incoming/ against the catalog by name, check each one against
           the site's checksum, and write a shell script that moves the good ones into place and
           writes their .json. Also reports unpacked copies of known downloads.
  todo     list the wanted downloads that are neither in the mirror nor in incoming/ yet
  verify   check every file in the mirror against its .json (size and sha512)
  index    write a TSV of everything in the mirror

Typical round, on a host that mounts the archive (read only is enough):

  winworld_mirror.py catalog --archive /mnt/software --out catalog.json
  winworld_mirror.py todo --archive /mnt/software --catalog catalog.json
  (download those in a browser into incoming/)
  winworld_mirror.py import --archive /mnt/software --catalog catalog.json \
      --target <archive root where the script runs> --out ww-import.sh --report ww-import.md
  (review, then run ww-import.sh where the archive is writable)
  winworld_mirror.py verify --archive /mnt/software

wanted.txt holds one product or release per line, as a URL or a slug, optionally followed by the
file names to keep from it (separated by " | "). A product alone means all its releases. Without
file names every download of the release is wanted.

  https://winworldpc.com/product/ms-dos/622 | Microsoft MS-DOS 6.22 Plus Enhanced Tools (3.5).7z
  windows-3/wfw-311
  sunos
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import html
import json
import os
import re
import shlex
import sys
import time
import urllib.parse
import urllib.request
import urllib.robotparser
from dataclasses import asdict, dataclass, field
from typing import Callable, Iterable

SITE = "https://winworldpc.com"
USER_AGENT = "software-archive-catalog/1 (personal limited mirror; pages only)"
MIRROR = "mirror/winworldpc"
DELAY = 1.0
CHUNK = 1 << 20
HASH_BY_LENGTH = {32: "md5", 40: "sha1", 64: "sha256", 128: "sha512"}
SKIP_DIRS = {".zfs", ".incomplete", "lost+found"}

Fetch = Callable[[str], str]


@dataclass
class Download:
    product: str
    release: str
    id: str
    name: str  # the file name the site serves, e.g. "Microsoft DOS 3.31 (3.5).7z"
    title: str = ""  # the link text on the release page
    version: str = ""
    tags: list[str] = field(default_factory=list)
    language: str = ""
    arch: list[str] = field(default_factory=list)
    media: str = ""
    size: str = ""  # as the site shows it, e.g. "3.86MB"
    checksum: str = ""
    checksum_type: str = ""
    wanted: bool = False

    @property
    def release_url(self) -> str:
        return f"{SITE}/product/{self.product}/{self.release}"

    @property
    def download_url(self) -> str:
        return f"{SITE}/download/{self.id}"

    @property
    def folder(self) -> str:
        return f"{self.product}/{self.release}"


# --- wanted.txt --------------------------------------------------------------------------------


@dataclass
class Want:
    product: str
    release: str  # "" = every release of the product
    names: list[str]  # [] = every download of the release


def parse_wanted(lines: Iterable[str]) -> list[Want]:
    wants = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        ref, _, rest = line.partition("|")
        ref = ref.strip()
        names = [n.strip() for n in rest.split("|") if n.strip()]
        path = urllib.parse.urlparse(ref).path if "://" in ref else ref
        parts = [p for p in path.strip("/").split("/") if p]
        if parts and parts[0] == "product":
            parts = parts[1:]
        if not parts or len(parts) > 2:
            raise ValueError(f"wanted.txt: not a product or release: {raw.rstrip()}")
        wants.append(Want(parts[0], parts[1] if len(parts) == 2 else "", names))
    return wants


# --- page parsing ------------------------------------------------------------------------------


def _text(fragment: str) -> str:
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", fragment))).strip()


def parse_product(page: str, product: str) -> list[str]:
    """Release slugs linked from a product page, in page order."""
    seen: list[str] = []
    for slug in re.findall(r'href="/product/' + re.escape(product) + r'/([^"/#?]+)"', page):
        if slug not in seen:
            seen.append(slug)
    return seen


def parse_release(page: str, product: str, release: str) -> list[Download]:
    """The downloads table of a release page."""
    out = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S):
        link = re.search(r'href="/download/([0-9a-fA-F-]+)"[^>]*title="([^"]*)"', row)
        if not link:
            continue
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        d = Download(product, release, link.group(1), html.unescape(link.group(2)))
        if cells:
            media = re.search(r'media-[^"]*"\s+title="([^"]*)"', cells[0])
            d.media = html.unescape(media.group(1)) if media else ""
            d.title = _text(cells[0])
        if len(cells) > 1:
            d.version = _text(re.sub(r"<span.*?</span>", "", cells[1], flags=re.S))
            d.tags = [_text(t) for t in re.findall(r"<span[^>]*>(.*?)</span>", cells[1], re.S) if _text(t)]
        if len(cells) > 2:
            d.language = _text(cells[2])
        if len(cells) > 3:
            d.arch = [html.unescape(a) for a in re.findall(r'arch-[^"]*"\s+title="([^"]*)"', cells[3])]
        if len(cells) > 4:
            size = re.search(r'<span[^>]*title="([0-9a-fA-F]*)"[^>]*>(.*?)</span>', cells[4], re.S)
            if size:
                d.checksum = size.group(1).lower()
                d.checksum_type = HASH_BY_LENGTH.get(len(d.checksum), "")
                d.size = _text(size.group(2))
            else:
                d.size = _text(cells[4])
        out.append(d)
    return out


# --- fetching ----------------------------------------------------------------------------------


class Fetcher:
    """Reads pages politely: robots.txt, a fixed User-Agent, a delay, and an optional disk cache."""

    def __init__(self, cache: str | None = None, delay: float = DELAY, opener: Fetch | None = None):
        self.cache = cache
        self.delay = delay
        self._open = opener or self._http
        self._last = 0.0
        self.robots = urllib.robotparser.RobotFileParser()
        self.robots.parse(self._get("/robots.txt", check=False).splitlines())

    def _http(self, url: str) -> str:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read().decode("utf-8", "replace")

    def _get(self, path: str, check: bool = True) -> str:
        url = SITE + path
        if check and not self.robots.can_fetch(USER_AGENT, url):
            raise PermissionError(f"robots.txt disallows {path}")
        cached = os.path.join(self.cache, path.strip("/").replace("/", "__") or "index") if self.cache else None
        if cached and os.path.exists(cached):
            with open(cached, encoding="utf-8") as f:
                return f.read()
        wait = self._last + self.delay - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        page = self._open(url)
        self._last = time.monotonic()
        if cached:
            os.makedirs(self.cache or ".", exist_ok=True)
            with open(cached, "w", encoding="utf-8") as f:
                f.write(page)
        return page

    def get(self, path: str) -> str:
        return self._get(path)


def catalog(wants: list[Want], fetch: Fetcher, log=print) -> list[Download]:
    releases: dict[tuple[str, str], list[Want]] = {}
    for w in wants:
        if w.release:
            releases.setdefault((w.product, w.release), []).append(w)
        else:
            for r in parse_product(fetch.get(f"/product/{w.product}"), w.product):
                releases.setdefault((w.product, r), []).append(w)
    out: list[Download] = []
    for (product, release), ws in releases.items():
        downloads = parse_release(fetch.get(f"/product/{product}/{release}"), product, release)
        log(f"{product}/{release}: {len(downloads)} downloads")
        everything = any(not w.names for w in ws)
        names = {n.casefold() for w in ws for n in w.names}
        for d in downloads:
            d.wanted = everything or d.name.casefold() in names or d.title.casefold() in names
        for n in names - {d.name.casefold() for d in downloads} - {d.title.casefold() for d in downloads}:
            log(f"  not on {product}/{release}: {n}")
        out.extend(downloads)
    return out


def load_catalog(path: str) -> list[Download]:
    with open(path, encoding="utf-8") as f:
        return [Download(**d) for d in json.load(f)]


# --- files -------------------------------------------------------------------------------------


def hashes(path: str, extra: str = "") -> dict[str, str]:
    algs = {"sha512": hashlib.sha512()}
    if extra and extra not in algs:
        algs[extra] = hashlib.new(extra)
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            for h in algs.values():
                h.update(chunk)
    return {k: h.hexdigest() for k, h in algs.items()}


def walk(root: str) -> Iterable[str]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            if not os.path.islink(path) and os.path.isfile(path):
                yield path


def sidecar(d: Download, size: int, sums: dict[str, str], when: str) -> dict:
    meta = {k: v for k, v in asdict(d).items() if k != "wanted"}
    meta.update(
        source="winworldpc",
        release_url=d.release_url,
        download_url=d.download_url,
        bytes=size,
        sha512=sums["sha512"],
        imported=when,
    )
    return meta


# --- import ------------------------------------------------------------------------------------


@dataclass
class Plan:
    moves: list[tuple[str, str, str, dict]] = field(default_factory=list)  # src, dst, sha512, sidecar
    duplicates: list[tuple[str, str, str]] = field(default_factory=list)  # src, mirror copy, sha512
    mismatched: list[tuple[str, Download, str]] = field(default_factory=list)
    unverified: list[str] = field(default_factory=list)  # moved, but the site lists no checksum
    ambiguous: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)  # .7z files the catalog doesn't know
    unpacked: list[tuple[str, Download, str]] = field(default_factory=list)  # dir, download, archive or ""


def _stem(name: str) -> str:
    return name[:-3] if name.lower().endswith(".7z") else name


def plan_import(archive: str, entries: list[Download], when: str) -> Plan:
    incoming = os.path.join(archive, "incoming")
    by_name: dict[str, list[Download]] = {}
    by_stem: dict[str, Download] = {}
    for d in entries:
        by_name.setdefault(d.name.casefold(), []).append(d)
        by_stem.setdefault(_stem(d.name).casefold(), d)
        by_stem.setdefault(d.title.casefold(), d)
    plan = Plan()
    archives: dict[str, str] = {}  # download id -> where its .7z ends up, for the unpacked report
    for path in walk(incoming):
        name = os.path.basename(path)
        if not name.lower().endswith(".7z"):
            continue
        rel = os.path.relpath(path, archive).replace(os.sep, "/")
        candidates = by_name.get(name.casefold(), [])
        if not candidates:
            plan.unknown.append(rel)
            continue
        size = os.path.getsize(path)
        types = {d.checksum_type for d in candidates if d.checksum_type} - {"sha512"}
        sums = hashes(path, next(iter(types)) if len(types) == 1 else "")
        matching = [d for d in candidates if d.checksum and sums.get(d.checksum_type) == d.checksum]
        if not matching:
            listed = [d for d in candidates if d.checksum]
            if listed:
                plan.mismatched.append((rel, listed[0], sums["sha512"]))
                continue
            if len(candidates) > 1:
                plan.ambiguous.append(rel)
                continue
            matching = candidates
            plan.unverified.append(rel)
        if len({d.folder for d in matching}) > 1:
            plan.ambiguous.append(rel)
            continue
        d = matching[0]
        dst_rel = f"{MIRROR}/{d.folder}/{d.name}"
        dst = os.path.join(archive, *dst_rel.split("/"))
        archives[d.id] = dst_rel
        if os.path.exists(dst):
            plan.duplicates.append((rel, dst_rel, sums["sha512"]))
        else:
            plan.moves.append((rel, dst_rel, sums["sha512"], sidecar(d, size, sums, when)))
    for dirpath, dirnames, _ in os.walk(incoming):
        dirnames[:] = sorted(x for x in dirnames if x not in SKIP_DIRS)
        for x in list(dirnames):
            d = by_stem.get(x.casefold())
            if d:
                rel = os.path.relpath(os.path.join(dirpath, x), archive).replace(os.sep, "/")
                plan.unpacked.append((rel, d, archives.get(d.id, "")))
                dirnames.remove(x)
    return plan


SCRIPT_HEADER = """#!/bin/sh
# Generated by winworld_mirror.py import on {when}. Review before running.
# Moves verified WinWorld downloads from incoming/ into {mirror}/ and writes their .json.
# Every file is hashed again first; anything that changed since the plan is skipped.
set -u
A={target}
moved=0; skipped=0; removed=0
h512() {{ if command -v sha512sum >/dev/null 2>&1; then sha512sum "$1" | cut -d' ' -f1; else sha512 -q "$1"; fi; }}
take() {{  # SRC DST SHA512: move SRC to DST if SRC is still that file and DST is free
  if [ ! -f "$A/$1" ] || [ -L "$A/$1" ]; then echo "skip (gone): $1"; skipped=$((skipped+1)); return 1; fi
  if [ -e "$A/$2" ]; then echo "skip (exists): $2"; skipped=$((skipped+1)); return 1; fi
  if [ "$(h512 "$A/$1")" != "$3" ]; then echo "skip (changed): $1"; skipped=$((skipped+1)); return 1; fi
  mkdir -p "$(dirname "$A/$2")" && mv "$A/$1" "$A/$2" && moved=$((moved+1)) && echo "moved: $2"
}}
drop() {{  # SRC COPY SHA512: remove SRC when the mirror already has the same file
  if [ -f "$A/$1" ] && [ ! -L "$A/$1" ] && [ "$(h512 "$A/$1")" = "$3" ] && [ "$(h512 "$A/$2")" = "$3" ]; then
    rm -f "$A/$1" && removed=$((removed+1)) && echo "removed duplicate: $1"
  else echo "skip (not identical): $1"; skipped=$((skipped+1)); fi
}}
"""

COMPARE = """
# Unpacked copies: compare each with its .7z. Nothing is deleted; remove the SAME ones yourself.
same() {  # DIR ARCHIVE
  t=$(mktemp -d "${TMPDIR:-/tmp}/ww.XXXXXX") || return
  if ! { bsdtar -xf "$A/$2" -C "$t" 2>/dev/null || tar -xf "$A/$2" -C "$t" 2>/dev/null; }; then
    echo "cannot unpack (needs bsdtar or 7z support in tar): $2"; rm -rf "$t"; return
  fi
  # either side may hold the files one level down, in a folder named like the download
  src=$t; [ -d "$t/$(basename "$1")" ] && src="$t/$(basename "$1")"
  dst=$A/$1; [ -d "$dst/$(basename "$1")" ] && dst="$dst/$(basename "$1")"
  if diff -rq "$src" "$dst" >/dev/null 2>&1; then echo "SAME: $1"
  else echo "DIFF: $1"; diff -rq "$src" "$dst" | head -5; fi
  rm -rf "$t"
}
"""


def write_script(plan: Plan, target: str, when: str) -> str:
    q = shlex.quote
    out = [SCRIPT_HEADER.format(when=when, mirror=MIRROR, target=q(target))]
    for src, dst, sha, meta in plan.moves:
        body = json.dumps(meta, indent=2, ensure_ascii=False)
        sidecar_path = q(dst + ".json")
        out.append(
            f"if take {q(src)} {q(dst)} {sha}; then\n"
            f"cat > \"$A\"/{sidecar_path} <<'WW_JSON_EOF'\n{body}\nWW_JSON_EOF\nfi\n"
        )
    for src, copy, sha in plan.duplicates:
        out.append(f"drop {q(src)} {q(copy)} {sha}\n")
    compare = [(rel, a) for rel, _, a in plan.unpacked if a]
    if compare:
        out.append(COMPARE)
        out.extend(f"same {q(rel)} {q(a)}\n" for rel, a in compare)
    out.append('echo "moved $moved, removed $removed duplicates, skipped $skipped"\n')
    return "".join(out)


def write_report(plan: Plan) -> str:
    out = ["# WinWorld import plan\n"]

    def section(title: str, rows: list[str], note: str = "") -> None:
        if rows:
            out.append(f"\n## {title} ({len(rows)})\n\n" + (note + "\n\n" if note else "") + "\n".join(rows) + "\n")

    section("To move into the mirror", [f"- `{s}` -> `{d}`" for s, d, _, _ in plan.moves])
    section("Already in the mirror (incoming copy removed if identical)", [f"- `{s}`" for s, _, _ in plan.duplicates])
    section(
        "Checksum differs from the site (left alone)",
        [f"- `{s}`: site {d.checksum_type} `{d.checksum[:16]}...`, {d.release_url}" for s, d, _ in plan.mismatched],
        "Download these again; the copy in incoming/ is not what the site serves.",
    )
    section("Moved without a site checksum", [f"- `{s}`" for s in plan.unverified])
    section("Name matches more than one release (left alone)", [f"- `{s}`" for s in plan.ambiguous])
    section(
        "Not in the catalog",
        [f"- `{s}`" for s in plan.unknown],
        "Add their release to wanted.txt and rerun catalog.",
    )
    section(
        "Unpacked copies",
        [
            f"- `{rel}`: " + (f"compared with `{a}` by the script" if a else f"no original yet: {d.download_url}")
            for rel, d, a in plan.unpacked
        ],
        "The mirror keeps the original .7z only; the lab unpacks on demand.",
    )
    return "".join(out)


# --- todo / verify / index ---------------------------------------------------------------------


def todo(archive: str, entries: list[Download]) -> list[Download]:
    mirror = os.path.join(archive, *MIRROR.split("/"))
    waiting = {os.path.basename(p).casefold() for p in walk(os.path.join(archive, "incoming"))}
    return [
        d
        for d in entries
        if d.wanted
        and d.name.casefold() not in waiting
        and not os.path.exists(os.path.join(mirror, *d.folder.split("/"), d.name))
    ]


def verify(archive: str, full: bool = True) -> list[str]:
    mirror = os.path.join(archive, *MIRROR.split("/"))
    problems = []
    for path in walk(mirror):
        rel = os.path.relpath(path, mirror).replace(os.sep, "/")
        if rel.count("/") < 2:
            continue  # wanted.txt, catalog.json, index.tsv
        if path.endswith(".json"):
            if not os.path.exists(path[:-5]):
                problems.append(f"metadata without file: {rel}")
            continue
        try:
            with open(path + ".json", encoding="utf-8") as f:
                meta = json.load(f)
        except (OSError, ValueError):
            problems.append(f"no metadata: {rel}")
            continue
        if os.path.getsize(path) != meta.get("bytes"):
            problems.append(f"size differs: {rel}")
        elif full and hashes(path)["sha512"] != meta.get("sha512"):
            problems.append(f"sha512 differs: {rel}")
    return problems


INDEX_COLUMNS = ("product", "release", "name", "version", "language", "media", "bytes", "checksum_type", "imported")


def index(archive: str) -> str:
    mirror = os.path.join(archive, *MIRROR.split("/"))
    rows = ["\t".join(INDEX_COLUMNS)]
    for path in walk(mirror):
        if path.endswith(".7z.json"):
            with open(path, encoding="utf-8") as f:
                meta = json.load(f)
            rows.append("\t".join(str(meta.get(c, "")).replace("\t", " ") for c in INDEX_COLUMNS))
    return "\n".join(rows) + "\n"


# --- cli ---------------------------------------------------------------------------------------


def _write(path: str | None, text: str) -> None:
    if path in (None, "-"):
        sys.stdout.write(text)
    else:
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("catalog", "import", "todo", "verify", "index"):
        s = sub.add_parser(name)
        s.add_argument("--archive", required=True, help="the archive root as mounted here")
        if name == "catalog":
            s.add_argument("--wanted", help=f"default: <archive>/{MIRROR}/wanted.txt")
            s.add_argument("--cache", help="keep fetched pages here and reuse them")
            s.add_argument("--delay", type=float, default=DELAY)
        if name in ("import", "todo"):
            s.add_argument("--catalog", required=True)
        if name == "import":
            s.add_argument("--target", help="the archive root where the script will run (default: --archive)")
            s.add_argument("--report", help="Markdown report (default: stdout)")
        if name == "verify":
            s.add_argument("--quick", action="store_true", help="sizes only")
        if name != "verify":
            s.add_argument("--out", help="output file (default: stdout)")
    a = p.parse_args(argv)
    when = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if a.cmd == "catalog":
        wanted = a.wanted or os.path.join(a.archive, *MIRROR.split("/"), "wanted.txt")
        with open(wanted, encoding="utf-8") as f:
            wants = parse_wanted(f)
        entries = catalog(wants, Fetcher(a.cache, a.delay), log=lambda m: print(m, file=sys.stderr))
        _write(a.out, json.dumps([asdict(d) for d in entries], indent=1, ensure_ascii=False) + "\n")
        print(f"{len(entries)} downloads, {sum(d.wanted for d in entries)} wanted", file=sys.stderr)
    elif a.cmd == "import":
        plan = plan_import(a.archive, load_catalog(a.catalog), when)
        _write(a.out, write_script(plan, a.target or a.archive, when))
        _write(a.report, write_report(plan))
    elif a.cmd == "todo":
        missing = todo(a.archive, load_catalog(a.catalog))
        lines = [f"# WinWorld downloads still wanted ({len(missing)})\n"]
        for d in missing:
            lines.append(f"- [ ] {d.folder}: {d.name} ({d.size}) {d.download_url}")
        _write(a.out, "\n".join(lines) + "\n")
    elif a.cmd == "verify":
        problems = verify(a.archive, full=not a.quick)
        for line in problems:
            print(line)
        print(f"{len(problems)} problems", file=sys.stderr)
        return 1 if problems else 0
    elif a.cmd == "index":
        _write(a.out, index(a.archive))
    return 0


if __name__ == "__main__":
    sys.exit(main())
