"""Build a CD image for retro guests from a recipe that names its sources in the software archive.

The archive (docs/plans/software-archive.md) keeps files as they were published, mostly packed. A recipe
says which of them go where on the disc, so an ISO can be made again at any time and nobody has to
remember how the last one was put together:

    # comment
    volume = DOSDRIVERS
    cutemouse         <- drivers/input/cutemouse21b4.zip!
    display/cirrus    <- drivers/video/cirrus/win_5446.zip!
    display           <- drivers/video/scitech/snap-dos-3.1.1.exe
    win9x/directx     <- apps/windows-9x/directx
    drivers           <- drivers/storage/drivers.zip! | CC.COM | RDISK*.COM
    .                 <- iso/dos_drivers/files

Left: a folder on the disc ("." is the root). Right: a path below the archive root. A folder stands for
its contents, a file for itself. "!" after an archive unpacks it, and what follows the "!" is a path
inside it, which can be another archive ("a.rar!b.zip!dir"). Globs after "|" keep only matching paths
(relative to the source, case-insensitive); a glob starting with "-" leaves paths out.

Two sources may not put different files at the same place: that is an error, not a silent choice.

Names: the default is ISO 9660 level 1 (8.3, what MSCDEX and every DOS can open) plus Joliet and Rock
Ridge, so Windows 9x and Linux see the long names on the same disc. "check" lists the names that DOS will
see shortened. "level = 31" writes 31-character ISO names without extensions instead (mkisofs -l, how the
first discs were made).

    build_iso.py check   --archive A RECIPE
    build_iso.py build   --archive A RECIPE --out X.iso
    build_iso.py compare OLD NEW          # each a folder or an ISO; by content, so renames don't hide

Needs bsdtar (Debian: libarchive-tools) for .7z and .rar, and genisoimage, mkisofs or xorriso for "build".
Standard library otherwise. The archive is only read.
"""

from __future__ import annotations

import argparse
import collections
import fnmatch
import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field

SECTOR = 2048
MAX_JOLIET = 64


class RecipeError(Exception):
    pass


@dataclass
class Entry:
    dest: str
    source: str
    include: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    line: int = 0

    def wants(self, rel: str) -> bool:
        low = rel.lower()
        if any(fnmatch.fnmatchcase(low, p.lower()) for p in self.exclude):
            return False
        return not self.include or any(fnmatch.fnmatchcase(low, p.lower()) for p in self.include)


@dataclass
class Recipe:
    volume: str = "CDROM"
    level: int = 1
    entries: list[Entry] = field(default_factory=list)


def _clean(path: str, line: int) -> str:
    parts = [p for p in path.strip().replace("\\", "/").split("/") if p not in ("", ".")]
    if ".." in parts or re.match(r"^\s*(/|[A-Za-z]:)", path):
        raise RecipeError(f"line {line}: path must stay below its root: {path}")
    return "/".join(parts)


def parse_recipe(text: str) -> Recipe:
    recipe = Recipe()
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "<-" in line:
            dest, _, right = line.partition("<-")
            source, *globs = [p.strip() for p in right.split("|")]
            if not source:
                raise RecipeError(f"line {n}: no source")
            e = Entry(_clean(dest, n), source, line=n)
            for g in globs:
                (e.exclude if g.startswith("-") else e.include).append(g.removeprefix("-").strip())
            recipe.entries.append(e)
            continue
        key, eq, value = (p.strip() for p in line.partition("="))
        if eq and key == "volume":
            if not re.fullmatch(r"[A-Z0-9_]{1,16}", value):
                raise RecipeError(f"line {n}: volume must be 1-16 of A-Z, 0-9 and _")
            recipe.volume = value
        elif eq and key == "level" and value in ("1", "31"):
            recipe.level = int(value)
        else:
            raise RecipeError(f"line {n}: not understood: {line}")
    if not recipe.entries:
        raise RecipeError("no sources in the recipe")
    return recipe


def _bsdtar() -> str | None:
    if found := shutil.which("bsdtar"):
        return found
    if os.name == "nt":  # Windows ships bsdtar as tar.exe; a tar.exe from elsewhere may be GNU tar
        system = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "tar.exe")
        return system if os.path.exists(system) else None
    return None


def unpack(path: str, dest: str) -> None:
    tar = _bsdtar()
    if tar:
        r = subprocess.run([tar, "-xf", path, "-C", dest], capture_output=True, text=True, errors="replace")
        if r.returncode == 0:
            return
        reason = (r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[0]
        raise RecipeError(f"cannot unpack {path}: {reason}")
    if zipfile.is_zipfile(path):
        try:
            with zipfile.ZipFile(path) as z:
                z.extractall(dest)
            return
        except NotImplementedError as e:
            raise RecipeError(f"cannot unpack {path}: {e}") from e
    raise RecipeError(f"cannot unpack {path}: bsdtar is needed (Debian: libarchive-tools)")


class Sources:
    """Resolves recipe sources to files, unpacking each archive once into a scratch folder."""

    def __init__(self, archive: str, scratch: str):
        self.archive = archive
        self.scratch = scratch
        self._unpacked: dict[str, str] = {}

    def resolve(self, source: str, line: int = 0) -> str:
        root = self.archive
        steps = source.split("!")
        key = ""
        for i, step in enumerate(steps):
            rel = _clean(step, line)
            path = _find(root, rel)
            if path is None:
                raise RecipeError(f"line {line}: not found: {'!'.join(steps[: i + 1])}")
            if i == len(steps) - 1:
                return path
            if not os.path.isfile(path):
                raise RecipeError(f"line {line}: not an archive file: {'!'.join(steps[: i + 1])}")
            key += rel + "!"
            if key not in self._unpacked:
                out = os.path.join(self.scratch, str(len(self._unpacked)))
                os.makedirs(out)
                unpack(path, out)
                self._unpacked[key] = out
            root = self._unpacked[key]
        raise AssertionError("unreachable")


def _find(root: str, rel: str) -> str | None:
    """root/rel, with a case-insensitive match where the exact name is missing (DOS archives vary)."""
    path = root
    for part in rel.split("/") if rel else []:
        exact = os.path.join(path, part)
        if os.path.lexists(exact):
            path = exact
            continue
        try:
            hits = [n for n in os.listdir(path) if n.lower() == part.lower()]
        except OSError:
            return None
        if len(hits) != 1:
            return None
        path = os.path.join(path, hits[0])
    return path if os.path.exists(path) else None


def walk(root: str) -> Iterator[tuple[str, str]]:
    """(path relative to root with /, real path) for every file below root."""

    def fail(e: OSError) -> None:
        raise e

    for d, dirs, files in os.walk(root, followlinks=True, onerror=fail):
        dirs.sort()
        for f in sorted(files):
            p = os.path.join(d, f)
            yield os.path.relpath(p, root).replace(os.sep, "/"), p


def sha1(path: str) -> str:
    h = hashlib.sha1(usedforsecurity=False)
    with open(path, "rb") as f:
        while b := f.read(1 << 20):
            h.update(b)
    return h.hexdigest()


def plan(recipe: Recipe, sources: Sources) -> dict[str, str]:
    """Disc path -> source file. Raises with every problem found, not just the first."""
    out: dict[str, str] = {}
    by_lower: dict[str, tuple[str, int]] = {}
    folders: dict[str, str] = {}
    problems: list[str] = []
    for e in recipe.entries:
        try:
            src = sources.resolve(e.source, e.line)
        except RecipeError as err:
            problems.append(str(err))
            continue
        files = [(os.path.basename(src), src)] if os.path.isfile(src) else list(walk(src))
        taken = [(rel, p) for rel, p in files if e.wants(rel)]
        if not taken:
            problems.append(f"line {e.line}: nothing taken from {e.source}")
        for rel, p in taken:
            disc = f"{e.dest}/{rel}" if e.dest else rel
            # one spelling per folder, or a case-sensitive host would write two folders with one name
            head, _, name = disc.rpartition("/")
            parts: list[str] = []
            for part in head.split("/") if head else []:
                low = "/".join([*parts, part]).lower()
                parts = folders.setdefault(low, "/".join([*parts, part])).split("/")
            disc = "/".join([*parts, name])
            seen = by_lower.get(disc.lower())
            if seen is None:
                by_lower[disc.lower()] = (disc, e.line)
                out[disc] = p
            elif os.path.getsize(out[seen[0]]) != os.path.getsize(p) or sha1(out[seen[0]]) != sha1(p):
                problems.append(f"line {e.line}: {disc} differs from the one line {seen[1]} puts there")
    problems += [f"{folders[k]} is both a file and a folder" for k in folders if k in by_lower]
    if problems:
        raise RecipeError("\n".join(problems))
    return out


def not_dos(name: str) -> bool:
    return not re.fullmatch(r"[A-Za-z0-9_]{1,8}(\.[A-Za-z0-9_]{0,3})?", name)


def shortened(paths: list[str]) -> list[str]:
    """Files and folders whose names DOS will see changed on a level 1 disc."""
    names = {"/".join(p.split("/")[: i + 1]) for p in paths for i in range(p.count("/") + 1)}
    return sorted((n for n in names if not_dos(n.rsplit("/", 1)[-1])), key=str.lower)


def iso_command(recipe: Recipe, out: str, tree: str) -> list[str]:
    tool = next((t for t in ("genisoimage", "mkisofs", "xorriso") if shutil.which(t)), None)
    if tool is None:
        raise RecipeError("genisoimage, mkisofs or xorriso is needed to write the ISO")
    cmd = [tool, "-as", "mkisofs"] if tool == "xorriso" else [tool]
    cmd += ["-quiet", "-V", recipe.volume]
    cmd += ["-l"] if recipe.level == 31 else ["-iso-level", "1", "-J", "-r"]
    if tool != "xorriso":
        cmd += ["-input-charset", "utf-8"]
    return [*cmd, "-o", out, tree]


def stage(files: dict[str, str], tree: str) -> None:
    for disc, src in files.items():
        dst = os.path.join(tree, *disc.split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy2(src, dst)


class Iso:
    """Files of an ISO 9660 image: the Joliet tree when there is one, else the primary one."""

    def __init__(self, path: str):
        self.f = open(path, "rb")
        self.joliet = False
        root = None
        for s in range(16, 64):
            vd = self._read(s, SECTOR)
            if vd[1:6] != b"CD001" or vd[0] == 255:
                break
            if vd[0] == 1 and root is None:
                root = vd[156:190]
            elif vd[0] == 2 and vd[88:91] in (b"%/@", b"%/C", b"%/E"):
                root, self.joliet = vd[156:190], True
        if root is None:
            self.f.close()
            raise RecipeError(f"{path}: not an ISO 9660 image")
        self.root = root

    def _read(self, sector: int, size: int) -> bytes:
        self.f.seek(sector * SECTOR)
        return self.f.read(size)

    def files(self) -> Iterator[tuple[str, int, int]]:
        todo = [("", self.root)]
        while todo:
            prefix, rec = todo.pop()
            lba, size = struct.unpack_from("<I", rec, 2)[0], struct.unpack_from("<I", rec, 10)[0]
            data, i = self._read(lba, size), 0
            while i < len(data):
                n = data[i]
                if n == 0:  # records don't cross sectors
                    i = (i // SECTOR + 1) * SECTOR
                    continue
                r = data[i : i + n]
                raw = r[33 : 33 + r[32]]
                i += n
                if raw in (b"\0", b"\1"):
                    continue
                name = raw.decode("utf-16-be" if self.joliet else "latin-1").split(";")[0].rstrip(".")
                if r[25] & 2:
                    todo.append((f"{prefix}{name}/", r))
                else:
                    yield prefix + name, struct.unpack_from("<I", r, 2)[0], struct.unpack_from("<I", r, 10)[0]

    def hashes(self) -> dict[str, str]:
        out = {}
        for path, lba, size in self.files():
            h = hashlib.sha1(usedforsecurity=False)
            self.f.seek(lba * SECTOR)
            left = size
            while left and (b := self.f.read(min(left, 1 << 20))):
                h.update(b)
                left -= len(b)
            out[path] = h.hexdigest()
        return out


def contents(path: str) -> dict[str, str]:
    if os.path.isdir(path):
        return {rel: sha1(p) for rel, p in walk(path)}
    iso = Iso(path)
    try:
        return iso.hashes()
    finally:
        iso.f.close()


def compare(old: dict[str, str], new: dict[str, str]) -> tuple[list[str], list[str]]:
    """(paths in old whose content new lacks, the reverse). Counts copies, ignores names."""

    def lacking(a: dict[str, str], b: dict[str, str]) -> list[str]:
        have = collections.Counter(b.values())
        names = {p.lower(): h for p, h in b.items()}
        # a file that is in place uses up its own copy first, so the report names the one that is gone
        order = sorted(a, key=lambda p: (names.get(p.lower()) != a[p], p.lower()))
        out = []
        for p in order:
            if have[a[p]]:
                have[a[p]] -= 1
            else:
                out.append(p)
        return sorted(out, key=str.lower)

    return lacking(old, new), lacking(new, old)


def _list(title: str, items: list[str], limit: int) -> None:
    print(f"{title}: {len(items)}")
    for i in items[:limit] if limit else items:
        print(f"  {i}")
    if limit and len(items) > limit:
        print(f"  ... and {len(items) - limit} more (--all)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, text in (("check", "resolve every source and report"), ("build", "write the ISO")):
        s = sub.add_parser(name, help=text)
        s.add_argument("recipe")
        s.add_argument("--archive", required=True, help="the archive root as mounted here")
        s.add_argument("--work", help="scratch folder's parent (default: the system's temp folder)")
        s.add_argument("--all", action="store_true", help="don't cut long lists")
        if name == "build":
            s.add_argument("--out", required=True, help="the ISO to write; must not exist yet")
    s = sub.add_parser("compare", help="which files differ between two folders or ISOs")
    s.add_argument("old")
    s.add_argument("new")
    s.add_argument("--all", action="store_true", help="don't cut long lists")
    args = parser.parse_args(argv)
    limit = 0 if args.all else 20

    try:
        if args.cmd == "compare":
            gone, added = compare(contents(args.old), contents(args.new))
            _list("only in old", gone, limit)
            _list("only in new", added, limit)
            return 1 if gone or added else 0

        with open(args.recipe, encoding="utf-8") as f:
            recipe = parse_recipe(f.read())
        out = os.path.abspath(args.out) if args.cmd == "build" else ""
        if out and os.path.exists(out):
            raise RecipeError(f"{out} exists; remove it or choose another name")
        with tempfile.TemporaryDirectory(prefix="build-iso-", dir=args.work) as tmp:
            os.mkdir(os.path.join(tmp, "src"))
            files = plan(recipe, Sources(args.archive, os.path.join(tmp, "src")))
            size = sum(os.path.getsize(p) for p in files.values())
            print(f"{len(files)} files, {size / 1e6:.1f} MB")
            if recipe.level == 1:
                _list("names DOS sees shortened (Windows 9x sees them in full)", shortened(list(files)), limit)
                long = [p for p in files if len(p.rsplit("/", 1)[-1]) > MAX_JOLIET]
                if long:
                    _list("names too long for Joliet, cut on the disc", long, limit)
            if out:
                tree = os.path.join(tmp, "tree")
                os.mkdir(tree)
                stage(files, tree)
                subprocess.run(iso_command(recipe, out, tree), check=True)
                gone, added = compare({p: sha1(s) for p, s in files.items()}, contents(out))
                if gone or added:
                    raise RecipeError(f"{out} does not hold what the recipe names: -{len(gone)} +{len(added)}")
                print(f"wrote {out} ({os.path.getsize(out)} bytes), read back and equal to its sources")
        return 0
    except (RecipeError, OSError, subprocess.CalledProcessError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
