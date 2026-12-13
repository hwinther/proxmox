# SPDX-License-Identifier: MIT
import os
import struct
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import build_iso as bi  # noqa: E402


def write(root, rel, data=b"x"):
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


def tiny_iso(path, name, data):
    """One file in the root of a primary-only image."""

    def record(ident, lba, size, flags):
        n = 33 + len(ident) + (1 - len(ident) % 2)
        r = bytearray(n)
        r[0] = n
        struct.pack_into("<I", r, 2, lba)
        struct.pack_into("<I", r, 10, size)
        r[25], r[32] = flags, len(ident)
        r[33 : 33 + len(ident)] = ident
        return bytes(r)

    vd = bytearray(bi.SECTOR)
    vd[0:6] = b"\x01CD001"
    vd[156:190] = record(b"\0", 18, bi.SECTOR, 2)
    end = b"\xffCD001".ljust(bi.SECTOR, b"\0")
    folder = record(b"\0", 18, bi.SECTOR, 2) + record(b"\1", 18, bi.SECTOR, 2) + record(name, 19, len(data), 0)
    with open(path, "wb") as f:
        f.write(bytes(16 * bi.SECTOR) + bytes(vd) + end + folder.ljust(bi.SECTOR, b"\0") + data)


class RecipeTest(unittest.TestCase):
    def test_parse(self):
        r = bi.parse_recipe("# c\nvolume = DOS1\nlevel = 31\n. <- files\na/b <- x (1).zip!d | *.COM | -old*\n")
        self.assertEqual((r.volume, r.level), ("DOS1", 31))
        self.assertEqual([(e.dest, e.source) for e in r.entries], [("", "files"), ("a/b", "x (1).zip!d")])
        self.assertTrue(r.entries[1].wants("A.com"))
        self.assertFalse(r.entries[1].wants("OLD.COM"))
        self.assertFalse(r.entries[1].wants("a.txt"))

    def test_rejects(self):
        for bad in ("", "a <- ", "../a <- b", "a <- b\nvolume = lower", "a <- b\nnonsense", "/a <- b"):
            with self.subTest(bad), self.assertRaises(bi.RecipeError):
                bi.parse_recipe(bad)

    def test_dos_names(self):
        self.assertEqual(
            bi.shortened(["ctmouse/a.exe", "cutemouse/ctm-br.exe", "A.TAR.GZ", "README"]),
            ["A.TAR.GZ", "cutemouse", "cutemouse/ctm-br.exe"],
        )


class PlanTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive = os.path.join(tmp.name, "archive")
        self.scratch = os.path.join(tmp.name, "scratch")
        os.makedirs(self.archive)
        os.makedirs(self.scratch)
        # zips only, so the tests need no bsdtar
        patch = mock.patch.object(bi, "_bsdtar", return_value=None)
        patch.start()
        self.addCleanup(patch.stop)

    def zip(self, rel, members):
        path = os.path.join(self.archive, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with zipfile.ZipFile(path, "w") as z:
            for name, data in members.items():
                z.writestr(name, data)
        return path

    def plan(self, text):
        files = bi.plan(bi.parse_recipe(text), bi.Sources(self.archive, self.scratch))
        got = {}
        for disc, src in files.items():
            with open(src, "rb") as f:
                got[disc] = f.read()
        return got

    def test_folder_file_and_archive(self):
        write(self.archive, "apps/one.exe", b"1")
        write(self.archive, "apps/dir/sub/two.exe", b"2")
        self.zip("apps/three.zip", {"bin/three.exe": b"3", "doc/three.txt": b"t"})
        got = self.plan("t <- apps/one.exe\nd <- apps/dir\nz <- apps/three.zip!bin\nraw <- apps/three.zip | *.zip")
        self.assertEqual(set(got), {"t/one.exe", "d/sub/two.exe", "z/three.exe", "raw/three.zip"})

    def test_nested_archive_and_case(self):
        inner = self.zip("tmp/inner.zip", {"NE2000.COM": b"n"})
        with open(inner, "rb") as f:
            self.zip("drivers/Outer.ZIP", {"Dir/Inner.zip": f.read()})
        self.assertEqual(self.plan("net <- drivers/outer.zip!dir/inner.zip!"), {"net/NE2000.COM": b"n"})

    def test_conflict_is_an_error_but_a_copy_is_not(self):
        write(self.archive, "a/README.TXT", b"a")
        write(self.archive, "b/readme.txt", b"a")
        write(self.archive, "c/readme.txt", b"c")
        self.assertEqual(self.plan(". <- a\n. <- b"), {"README.TXT": b"a"})
        with self.assertRaisesRegex(bi.RecipeError, "line 2: readme.txt differs from the one line 1"):
            self.plan(". <- a\n. <- c")

    def test_folders_get_one_spelling(self):
        write(self.archive, "a/Tools/x", b"1")
        write(self.archive, "b/TOOLS/y", b"2")
        self.assertEqual(set(self.plan(". <- a\n. <- b")), {"Tools/x", "Tools/y"})

    def test_file_where_a_folder_is(self):
        write(self.archive, "a/tools", b"1")
        write(self.archive, "b/tools/y", b"2")
        with self.assertRaisesRegex(bi.RecipeError, "both a file and a folder"):
            self.plan(". <- a\n. <- b")

    def test_reports_every_problem(self):
        write(self.archive, "a/x.txt")
        with self.assertRaises(bi.RecipeError) as e:
            self.plan("a <- gone.zip!\nb <- a | *.exe\nc <- a/x.txt!y")
        self.assertEqual(len(str(e.exception).splitlines()), 3)

    def test_rar_without_bsdtar_says_what_to_install(self):
        write(self.archive, "a.rar", b"Rar!")
        with self.assertRaisesRegex(bi.RecipeError, "libarchive-tools"):
            self.plan(". <- a.rar!")


class CompareTest(unittest.TestCase):
    def test_renames_are_equal_and_lost_copies_are_not(self):
        self.assertEqual(bi.compare({"LONG~1.TXT": "h"}, {"long name.txt": "h"}), ([], []))
        self.assertEqual(bi.compare({"a": "h", "b": "h"}, {"b": "h"}), (["a"], []))

    def test_iso_against_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            iso = os.path.join(tmp, "x.iso")
            tiny_iso(iso, b"READ_ME.TXT;1", b"hello")
            write(tmp, "tree/read-me.txt", b"hello")
            self.assertEqual(list(bi.contents(iso)), ["READ_ME.TXT"])
            with mock.patch("builtins.print"):
                self.assertEqual(bi.main(["compare", iso, os.path.join(tmp, "tree")]), 0)
                write(tmp, "tree/new", b"n")
                self.assertEqual(bi.main(["compare", iso, os.path.join(tmp, "tree")]), 1)

    def test_not_an_iso(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch("builtins.print"):
            self.assertEqual(bi.main(["compare", write(tmp, "a"), tmp]), 2)


class CommandTest(unittest.TestCase):
    def test_levels(self):
        with mock.patch.object(bi.shutil, "which", side_effect=lambda t: t if t == "genisoimage" else None):
            dos = bi.iso_command(bi.Recipe(volume="V"), "o.iso", "t")
            long = bi.iso_command(bi.Recipe(volume="V", level=31), "o.iso", "t")
        self.assertIn("-J", dos)
        self.assertEqual(dos[dos.index("-iso-level") + 1], "1")
        self.assertIn("-l", long)
        self.assertNotIn("-J", long)


if __name__ == "__main__":
    unittest.main()
