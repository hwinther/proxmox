# SPDX-License-Identifier: MIT
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import software_inventory as si  # noqa: E402


def put(root, rel, data, mtime=1_700_000_000):
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    os.utime(path, (mtime, mtime))
    return path


class Scan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.lab = os.path.join(self.tmp.name, "lab")
        self.sw = os.path.join(self.tmp.name, "sw")
        put(self.lab, "iso/sol26.iso", b"A" * 10, mtime=1_600_000_000)
        put(self.lab, "iso/unique.iso", b"U" * 7)
        put(self.lab, "proms/ss5.bin", b"P" * 3)
        put(self.sw, "torrent/Solaris/sol26.iso", b"A" * 10)
        put(self.sw, "torrent/half.iso.!qB", b"A" * 10)
        put(self.sw, "torrent/.incomplete/x.iso", b"A" * 10)
        put(self.sw, ".zfs/snapshot/s/os/old.iso", b"A" * 10)
        put(self.sw, "os/same-size.iso", b"B" * 10)
        self.roots = [("lab", self.lab), ("software", self.sw)]

    def tearDown(self):
        self.tmp.cleanup()

    def test_skips_and_hashes_only_shared_sizes(self):
        entries = si.scan(self.roots, hash_all=False, previous=[])
        paths = sorted(e.where for e in entries)
        self.assertEqual(
            paths,
            [
                "lab:iso/sol26.iso",
                "lab:iso/unique.iso",
                "lab:proms/ss5.bin",
                "software:os/same-size.iso",
                "software:torrent/Solaris/sol26.iso",
            ],
        )
        hashed = {e.where for e in entries if e.sha256}
        self.assertEqual(
            hashed, {"lab:iso/sol26.iso", "software:os/same-size.iso", "software:torrent/Solaris/sol26.iso"}
        )

    def test_symlinks_are_not_data(self):
        if not hasattr(os, "symlink"):
            self.skipTest("no symlinks")
        try:
            os.symlink("iso/sol26.iso", os.path.join(self.lab, "link.iso"))
        except OSError:
            self.skipTest("symlinks not permitted here")
        entries = si.scan(self.roots, hash_all=False, previous=[])
        self.assertNotIn("lab:link.iso", {e.where for e in entries})

    def test_previous_hash_reused_when_unchanged(self):
        first = si.scan(self.roots, hash_all=True, previous=[])
        for e in first:
            if e.sha256:
                e.sha256 = "f" * 64
        again = si.scan(self.roots, hash_all=True, previous=first)
        self.assertTrue(all(e.sha256 == "f" * 64 for e in again if e.size))

    def test_sizes_from_another_host(self):
        other = [si.Entry("pve", "iso/x.iso", 7, 1)]
        entries = si.scan(self.roots, hash_all=False, previous=[], other=other)
        self.assertIn("lab:iso/unique.iso", {e.where for e in entries if e.sha256})

    def test_exclude_leaves_out_a_folder(self):
        put(self.lab, "disks/vm.qcow2", b"D" * 10)
        entries = si.scan(self.roots, hash_all=False, previous=[], exclude=si.parse_excludes(["lab:disks"]))
        self.assertNotIn("lab:disks/vm.qcow2", {e.where for e in entries})
        with self.assertRaises(SystemExit):
            si.parse_excludes(["disks"])

    def test_manifest_round_trip(self):
        e = si.Entry("lab", "a b/c.iso", 5, 7, "ab" * 32)
        self.assertEqual(si.Entry.from_json(e.to_json()), e)


class Plan(unittest.TestCase):
    def test_keeps_the_seeded_copy_and_links_the_rest(self):
        h = "1" * 64
        entries = [
            si.Entry("lab", "iso/sol26.iso", 10, 1, h),
            si.Entry("software", "torrent/Solaris/sol26.iso", 10, 5, h),
            si.Entry("software", "os/sol26.iso", 10, 2, h),
            si.Entry("lab", "proms/ss5-prom.bin", 3, 1, None),
        ]
        report = si.plan(entries, "software")
        row = next(line for line in report.splitlines() if "torrent/Solaris" in line and line.startswith("|"))
        self.assertIn("| `software:torrent/Solaris/sol26.iso` | `torrent/Solaris/sol26.iso` |", row)
        self.assertIn("`lab:iso/sol26.iso`", row)
        self.assertIn("`software:os/sol26.iso`", row)
        self.assertIn("| lab | `proms` | 1 | 0.00 | `firmware/proms` |", report)
        self.assertIn("| lab | `iso` | 1 | 0.00 | torrent/ |", report)

    def test_outside_only_duplicates_count_once_as_missing(self):
        h = "2" * 64
        entries = [
            si.Entry("lab", "iso/a.iso", 4, 1, h),
            si.Entry("pve", "iso/a.iso", 4, 2, h),
            si.Entry("pve", "iso/b.iso", 6, 2, None),
        ]
        report = si.plan(entries, "software")
        self.assertIn("| lab | `iso` | 1 | 0.00 | `os/iso` |", report)
        self.assertIn("| pve | `iso` | 1 | 0.00 | `os/iso` |", report)
        self.assertIn("Total: 2 files", report)

    def test_mirror_copy_kept_before_other_archive_copies(self):
        h = "3" * 64
        g = [
            si.Entry("software", "os/w/a.7z", 5, 1, h),
            si.Entry("software", "mirror/winworldpc/W/1.0/a.7z", 5, 9, h),
            si.Entry("lab", "a.7z", 5, 0, h),
        ]
        self.assertEqual(si.keeper(g, "software").path, "mirror/winworldpc/W/1.0/a.7z")
        g.append(si.Entry("software", "torrent/w/a.7z", 5, 9, h))
        self.assertEqual(si.keeper(g, "software").path, "torrent/w/a.7z")

    def test_links_script_only_for_copies_the_archive_has(self):
        h = "4" * 64
        entries = [
            si.Entry("local", "win98'1.iso", 8, 1, h),
            si.Entry("software", "torrent/w98/WINDOWS_98_1.iso", 8, 1, h),
            si.Entry("local", "only-here.iso", 9, 1, "5" * 64),
            si.Entry("nas", "win98.iso", 8, 1, h),
        ]
        script = si.links(entries, "software", "local", "/var/lib/vz/template/iso", "/mnt/software")
        lines = [ln for ln in script.splitlines() if ln.startswith("link ")]
        self.assertEqual(
            lines,
            ["link '/var/lib/vz/template/iso/win98'\\''1.iso' " "'/mnt/software/torrent/w98/WINDOWS_98_1.iso' " + h],
        )
        self.assertIn("planned 1 files", script)

    def test_links_script_runs(self):
        import shutil
        import subprocess

        if not shutil.which("sh") or not shutil.which("sha256sum") or os.name == "nt":
            self.skipTest("needs a POSIX shell")
        with tempfile.TemporaryDirectory() as t:
            a = put(t, "local/a.iso", b"same")
            b = put(t, "sw/torrent/a.iso", b"same")
            c = put(t, "local/c.iso", b"diff")
            put(t, "sw/torrent/c.iso", b"DIFF")
            import hashlib

            hs = hashlib.sha256(b"same").hexdigest()
            entries = [
                si.Entry("local", "a.iso", 4, 1, hs),
                si.Entry("software", "torrent/a.iso", 4, 1, hs),
                si.Entry("local", "c.iso", 4, 1, hs),
                si.Entry("software", "torrent/c.iso", 4, 1, hs),
            ]
            script = si.links(entries, "software", "local", os.path.join(t, "local"), os.path.join(t, "sw"))
            out = subprocess.run(["sh", "-c", script], capture_output=True, text=True).stdout
            self.assertTrue(os.path.islink(a) and os.path.realpath(a) == os.path.realpath(b))
            self.assertFalse(os.path.islink(c))
            self.assertIn("linked 1, skipped 1", out)

    def test_destination_rules(self):
        self.assertEqual(
            si.destination(si.Entry("lab", "Win98/drivers/vbe.zip", 1, 1), "software"), "drivers/Win98/drivers/vbe.zip"
        )
        self.assertEqual(si.destination(si.Entry("lab", "iso/sol26.iso", 1, 1), "software"), "os/iso/sol26.iso")
        self.assertEqual(si.destination(si.Entry("software", "games/x.zip", 1, 1), "software"), "games/x.zip")

    def test_bad_root_spec(self):
        with self.assertRaises(SystemExit):
            si.parse_roots(["nolabel"])
        with self.assertRaises(SystemExit):
            si.parse_roots(["a=/x", "a=/y"])


if __name__ == "__main__":
    unittest.main()
