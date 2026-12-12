#!/usr/bin/env python3
"""
Inventory of the software archive and the places it replaces (docs/plans/software-archive.md).

It never copies, moves, links or deletes anything itself: it reads files and writes reports, and
`links` writes a shell script for a person to review and run.

  scan   walk one or more roots and write a manifest (JSON lines: root label, relative path,
         size, mtime, and sha256 for files whose size is shared with another file)
  plan   read one or more manifests, group identical files and write a Markdown report: for each
         group the copy to keep, where it would go under Software/, and the copies that would
         become links
  links  write a script that replaces the copies in one root by symlinks to the archive's copy

Run scan once per host, for example:

  software_inventory.py scan --out runner.jsonl --exclude lab:disks lab=/mnt/os software=/mnt/software
  software_inventory.py scan --out pve.jsonl local=/var/lib/vz/template/iso nas=/mnt/pve/nfs_truenas/template/iso
  software_inventory.py plan --out report.md runner.jsonl pve.jsonl
  software_inventory.py links --out local-links.sh --root local=/var/lib/vz/template/iso \
      --archive-path /mnt/software runner.jsonl pve.jsonl

Hashing is by size first: a file whose size no other file in the scan has can't have a copy,
so it isn't read. Scan the second host with --sizes-from <first host's manifest>, then rescan the
first with --sizes-from <second> --previous <its own> (only the new candidates are read).
--hash all reads everything (slow over NFS). --previous reuses hashes from an earlier manifest
when the size and mtime are unchanged.

The links script checks each pair again before it touches anything: both files must exist, the
local one must still be a regular file, and both must have the sha256 from the manifest.
Otherwise it skips that file. Each link is made next to the file and renamed over it, so the
name never disappears.

Skipped everywhere: incomplete torrent downloads (*.!qB, anything under .incomplete/), the
ZFS snapshot directory (.zfs/) and symbolic links (they are what the plan creates, not data).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Iterable, Iterator

SKIP_DIRS = {".zfs", ".incomplete", "lost+found"}
SKIP_SUFFIXES = (".!qB",)
CHUNK = 1 << 20

# Top-level folders of the archive, and how a file is sorted into one when it isn't there yet.
# The first rule whose words appear in the lower-cased path wins; the default is os/.
FOLDERS = ("torrent", "mirror", "incoming", "os", "apps", "drivers", "games", "firmware")
RULES = (
    ("firmware", ("prom", "bios", "firmware", "option-rom", "optionrom", ".rom")),
    ("drivers", ("driver", "drivers", "softgpu", "glide", "voodoo")),
    ("games", ("game", "games", "doom", "quake", "freedoom")),
    ("apps", ("apps", "sdk", "office", "compiler", "devtools", "sunfreeware", "msdn")),
)


@dataclass
class Entry:
    root: str
    path: str
    size: int
    mtime: int
    sha256: str | None = None

    @property
    def where(self) -> str:
        return f"{self.root}:{self.path}"

    def to_json(self) -> str:
        d = {"root": self.root, "path": self.path, "size": self.size, "mtime": self.mtime}
        if self.sha256:
            d["sha256"] = self.sha256
        return json.dumps(d, sort_keys=True)

    @classmethod
    def from_json(cls, line: str) -> "Entry":
        d = json.loads(line)
        return cls(d["root"], d["path"], int(d["size"]), int(d["mtime"]), d.get("sha256"))


def skipped(rel: str) -> bool:
    parts = PurePosixPath(rel).parts
    return any(p in SKIP_DIRS for p in parts[:-1]) or rel.endswith(SKIP_SUFFIXES)


def walk(label: str, root: str, exclude: Iterable[str] = ()) -> Iterator[Entry]:
    """Regular files under root (no links, nothing skipped), paths relative to it. exclude holds
    folder paths relative to root that are left out with everything below them."""
    excluded = {x.strip("/") for x in exclude}
    for top, dirs, files in os.walk(root):
        rel_top = os.path.relpath(top, root).replace(os.sep, "/")
        prefix = "" if rel_top == "." else rel_top + "/"
        dirs[:] = sorted(
            d
            for d in dirs
            if d not in SKIP_DIRS and prefix + d not in excluded and not os.path.islink(os.path.join(top, d))
        )
        for name in sorted(files):
            full = os.path.join(top, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            if skipped(rel):
                continue
            try:
                st = os.lstat(full)
            except OSError as e:
                print(f"skip {label}:{rel}: {e}", file=sys.stderr)
                continue
            if not os.path.isfile(full) or os.path.islink(full):
                continue
            yield Entry(label, rel, st.st_size, int(st.st_mtime))


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def parse_roots(specs: Iterable[str]) -> list[tuple[str, str]]:
    roots = []
    for spec in specs:
        label, sep, path = spec.partition("=")
        if not sep or not label or not path:
            raise SystemExit(f"root {spec!r}: expected LABEL=PATH")
        roots.append((label, path))
    labels = [label for label, _ in roots]
    if len(set(labels)) != len(labels):
        raise SystemExit("root labels must be unique")
    return roots


def load(paths: Iterable[str]) -> list[Entry]:
    out = []
    for p in paths:
        with open(p, encoding="utf-8") as f:
            out.extend(Entry.from_json(line) for line in f if line.strip())
    return out


def parse_excludes(specs: Iterable[str]) -> dict[str, list[str]]:
    out = defaultdict(list)
    for spec in specs:
        label, sep, path = spec.partition(":")
        if not sep or not label or not path:
            raise SystemExit(f"exclude {spec!r}: expected LABEL:FOLDER")
        out[label].append(path)
    return out


def scan(
    roots: list[tuple[str, str]],
    hash_all: bool,
    previous: list[Entry],
    other: list[Entry] = (),
    exclude: dict[str, list[str]] | None = None,
) -> list[Entry]:
    """other: entries from another host's manifest; their sizes count as shared, so that a file
    whose only copy is on that host is hashed here too. exclude: folders to leave out, per root."""
    exclude = exclude or {}
    entries = [e for label, path in roots for e in walk(label, path, exclude.get(label, ()))]
    sizes = defaultdict(int)
    for e in list(entries) + list(other):
        sizes[e.size] += 1
    known = {(e.root, e.path, e.size, e.mtime): e.sha256 for e in previous if e.sha256}
    base = dict(roots)
    for e in entries:
        if not (hash_all or sizes[e.size] > 1) or e.size == 0:
            continue
        e.sha256 = known.get((e.root, e.path, e.size, e.mtime))
        if e.sha256 is None:
            try:
                e.sha256 = sha256_of(os.path.join(base[e.root], e.path))
            except OSError as err:
                print(f"skip hash {e.where}: {err}", file=sys.stderr)
    return entries


def destination(entry: Entry, archive: str) -> str:
    """Where the kept copy would live under Software/ (its own path if it is there already)."""
    if entry.root == archive:
        return entry.path
    low = entry.path.lower()
    folder = next((f for f, words in RULES if any(w in low for w in words)), "os")
    return f"{folder}/{entry.path}"


def keeper(group: list[Entry], archive: str) -> Entry:
    """The copy to keep: in the archive's torrent/ first (it is seeded), then its mirror/ (kept as
    the source publishes it), then elsewhere in the archive but not incoming/, then incoming/,
    then the oldest."""

    def rank(e: Entry) -> tuple:
        in_archive = e.root == archive
        source = (
            0
            if in_archive and e.path.startswith("torrent/")
            else 1
            if in_archive and e.path.startswith("mirror/")
            else 3
            if in_archive and e.path.startswith("incoming/")
            else 2
        )
        return (source, not in_archive, e.mtime, e.where)

    return min(group, key=rank)


def plan(entries: list[Entry], archive: str) -> str:
    groups = defaultdict(list)
    for e in entries:
        if e.sha256:
            groups[(e.size, e.sha256)].append(e)
    dups = sorted((g for g in groups.values() if len(g) > 1), key=lambda g: (-g[0].size, g[0].sha256))
    hashed_ids = {id(e) for g in groups.values() for e in g}
    singles = [e for e in entries if id(e) not in hashed_ids or len(groups[(e.size, e.sha256)]) == 1]

    by_root = defaultdict(lambda: [0, 0])
    for e in entries:
        by_root[e.root][0] += 1
        by_root[e.root][1] += e.size
    saved = sum(e.size for g in dups for e in g) - sum(g[0].size for g in dups)

    lines = [
        "# Software archive inventory (dry run)",
        "",
        "Nothing was changed. Sizes in GiB.",
        "",
        "| Root | Files | Size |",
        "|---|---:|---:|",
    ]
    for root in sorted(by_root):
        n, size = by_root[root]
        lines.append(f"| {root} | {n} | {gib(size)} |")
    lines += ["", f"Groups of identical files: {len(dups)}; links instead of copies would free {gib(saved)} GiB.", ""]

    lines += ["## Identical files", "", "| Size | Keep | Under Software/ | Becomes a link |", "|---:|---|---|---|"]
    for g in dups:
        k = keeper(g, archive)
        others = "<br>".join(md(e.where) for e in sorted(g, key=lambda e: e.where) if e is not k)
        lines.append(f"| {gib(k.size)} | {md(k.where)} | {md(destination(k, archive))} | {others} |")

    # Copies outside the archive whose content the archive already has. They can be removed, or
    # replaced by links, without copying anything in first.
    covered = defaultdict(lambda: [0, 0, set()])
    for g in dups:
        inside = [e for e in g if e.root == archive]
        if not inside:
            continue
        k = keeper(g, archive)
        for e in g:
            if e.root != archive:
                c = covered[(e.root, folder_of(e.path))]
                c[0] += 1
                c[1] += e.size
                c[2].add(top_folder(k.path))
    lines += [
        "",
        "## Outside copies the archive already has",
        "",
        "They can be removed, or replaced by links, once their consumer reads from the archive.",
        "",
        "| Root | Folder | Files | Size | Archive copy in |",
        "|---|---|---:|---:|---|",
    ]
    for (root, folder), (n, size, where) in sorted(covered.items()):
        lines.append(f"| {root} | {md(folder)} | {n} | {gib(size)} | {', '.join(sorted(where))} |")
    lines += [
        "",
        f"Total: {sum(c[0] for c in covered.values())} files, " f"{gib(sum(c[1] for c in covered.values()))} GiB.",
        "",
    ]

    # Content with no copy in the archive (unique, or duplicated only outside it), one line per
    # folder. A group duplicated only outside the archive is counted once, at its kept copy.
    missing = defaultdict(lambda: [0, 0])
    for g in dups:
        if not any(e.root == archive for e in g):
            k = keeper(g, archive)
            m = missing[(k.root, folder_of(k.path))]
            m[0] += 1
            m[1] += k.size
    for e in singles:
        if e.root != archive:
            m = missing[(e.root, folder_of(e.path))]
            m[0] += 1
            m[1] += e.size
    lines += [
        "## Not in the archive yet",
        "",
        "| Root | Folder | Files | Size | Suggested under Software/ |",
        "|---|---|---:|---:|---|",
    ]
    for (root, folder), (n, size) in sorted(missing.items()):
        dest = folder_of(destination(Entry(root, f"{folder}/x", 0, 0), archive))
        lines.append(f"| {root} | {md(folder)} | {n} | {gib(size)} | {md(dest)} |")
    lines += [
        "",
        f"Total: {sum(m[0] for m in missing.values())} files, " f"{gib(sum(m[1] for m in missing.values()))} GiB.",
    ]
    return "\n".join(lines) + "\n"


LINKS_HEADER = """#!/bin/sh
# Generated by software_inventory.py links. Review before running.
# Replaces copies in {root} by symlinks to the identical file in the archive.
set -u
ok=0; skipped=0
link() {  # link LOCAL TARGET SHA256
  if [ ! -f "$1" ] || [ -L "$1" ]; then echo "skip (not a regular file): $1"; skipped=$((skipped+1)); return; fi
  if [ ! -f "$2" ]; then echo "skip (archive copy missing): $2"; skipped=$((skipped+1)); return; fi
  a=$(sha256sum < "$1" | cut -d' ' -f1); b=$(sha256sum < "$2" | cut -d' ' -f1)
  if [ "$a" != "$3" ] || [ "$b" != "$3" ]; then echo "skip (sha256 differs): $1"; skipped=$((skipped+1)); return; fi
  ln -s "$2" "$1.link-tmp" && mv -f "$1.link-tmp" "$1" && { echo "linked: $1"; ok=$((ok+1)); }
}
"""


def links(entries: list[Entry], archive: str, root: str, root_path: str, archive_path: str) -> str:
    groups = defaultdict(list)
    for e in entries:
        if e.sha256:
            groups[(e.size, e.sha256)].append(e)
    rows = []
    for (size, sha), g in groups.items():
        inside = [e for e in g if e.root == archive]
        if not inside:
            continue
        k = keeper(g, archive)
        if k.path.startswith("incoming/"):
            continue  # staging: it moves on, and a link to it would break
        for e in g:
            if e.root == root:
                rows.append((e.path, k.path, sha, size))
    out = [LINKS_HEADER.replace("{root}", root_path)]
    total = 0
    for path, target, sha, size in sorted(rows):
        total += size
        out.append(f"link {sh(posix_join(root_path, path))} {sh(posix_join(archive_path, target))} {sha}")
    out.append(f'echo "linked $ok, skipped $skipped (planned {len(rows)} files, {gib(total)} GiB)"')
    return "\n".join(out) + "\n"


def posix_join(base: str, rel: str) -> str:
    return base.rstrip("/") + "/" + rel


def sh(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


def folder_of(path: str) -> str:
    parent = str(PurePosixPath(path).parent)
    return "." if parent in ("", ".") else parent


def top_folder(path: str) -> str:
    parts = PurePosixPath(path).parts
    return parts[0] + "/" if len(parts) > 1 else "."


def gib(n: int) -> str:
    return f"{n / (1 << 30):.2f}"


def md(s: str) -> str:
    return "`" + s.replace("`", "'").replace("|", "\\|") + "`"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan", help="write a manifest of one or more roots")
    s.add_argument("--out", required=True, help="manifest to write (JSON lines)")
    s.add_argument("--hash", choices=("dups", "all"), default="dups")
    s.add_argument("--previous", action="append", default=[], help="earlier manifest to reuse hashes from")
    s.add_argument(
        "--sizes-from", action="append", default=[], help="another host's manifest: a size found there counts as shared"
    )
    s.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="LABEL:FOLDER",
        help="leave out one folder of a root and everything below it, e.g. lab:disks",
    )
    s.add_argument("roots", nargs="+", metavar="LABEL=PATH")
    p = sub.add_parser("plan", help="write the report from manifests")
    p.add_argument("--out", required=True, help="Markdown report to write")
    p.add_argument("--archive", default="software", help="root label of the archive itself")
    p.add_argument("manifests", nargs="+")
    k = sub.add_parser("links", help="write a script that replaces one root's copies by symlinks")
    k.add_argument("--out", required=True, help="shell script to write")
    k.add_argument("--archive", default="software", help="root label of the archive itself")
    k.add_argument(
        "--root",
        required=True,
        metavar="LABEL=PATH",
        help="the root whose copies become links, and its path on the host that runs the script",
    )
    k.add_argument("--archive-path", required=True, help="where the archive is mounted on that host")
    k.add_argument("manifests", nargs="+")
    a = ap.parse_args(argv)

    if a.cmd == "links":
        ((label, path),) = parse_roots([a.root])
        if label == a.archive:
            raise SystemExit("--root must not be the archive")
        with open(a.out, "w", encoding="utf-8", newline="\n") as f:
            f.write(links(load(a.manifests), a.archive, label, path, a.archive_path))
        print(f"script -> {a.out}")
        return 0

    if a.cmd == "scan":
        entries = scan(
            parse_roots(a.roots), a.hash == "all", load(a.previous), load(a.sizes_from), parse_excludes(a.exclude)
        )
        with open(a.out, "w", encoding="utf-8") as f:
            for e in entries:
                f.write(e.to_json() + "\n")
        print(f"{len(entries)} files, {sum(1 for e in entries if e.sha256)} hashed -> {a.out}")
    else:
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(plan(load(a.manifests), a.archive))
        print(f"report -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
