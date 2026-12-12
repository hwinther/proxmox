# SPDX-License-Identifier: MIT
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import winworld_mirror as ww  # noqa: E402

DOS = b"dos 3.31 archive"
DOS_SHA1 = hashlib.sha1(DOS).hexdigest()
WIN = b"windows 3.1 archive"
WIN_SHA512 = hashlib.sha512(WIN).hexdigest()


def row(uuid, name, title, version, lang, size, checksum, media="3½ Floppy", tags=("", "Upgrade")):
    spans = "".join(f'<span class="badge">{t}</span>' for t in tags)
    return f"""
    <tr>
      <td><a href="/download/{uuid}" title="{name}">
          <img src="/res/img/site-icons/media-35Floppy.png" title="{media}"> {title}</a></td>
      <td>
          {version}
          {spans}
      </td>
      <td>{lang}</td>
      <td align="right"><img src="/res/img/site-icons/arch-x86.png" title="x86"></td>
      <td><span title="{checksum}">{size}</span></td>
      <td>4</td>
    </tr>"""


RELEASE_331 = (
    "<table><tr><th>Download name</th></tr>"
    + row(
        "40c2b855-aaaa",
        "Microsoft DOS 3.31 (3.5).7z",
        "Microsoft DOS 3.31 (3.5-720k)",
        "3.31",
        "English",
        "1.2MB",
        DOS_SHA1,
    )
    + row(
        "40c2a912-bbbb",
        "Microsoft DOS 3.31 [Compaq OEM] (3.5).7z",
        "Microsoft DOS 3.31 [Compaq OEM] (3.5)",
        "3.31",
        "English",
        "1.5MB",
        "ab" * 64,
    )
    + "</table>"
)
RELEASE_31 = (
    "<table>"
    + row(
        "41574932-cccc",
        "Microsoft Windows 3.1 (3.10.103) (3.5).7z",
        "Microsoft Windows 3.1 (3.10.103) (3.5-1.44mb)",
        "3.1",
        "English",
        "7MB",
        WIN_SHA512,
    )
    + "</table>"
)
PRODUCT_MSDOS = (
    '<a href="/product/ms-dos/331">3.31</a> <a href="/product/ms-dos/331">again</a> <a href="/product/ms-dos/50">5</a>'
)
RELEASE_50 = "<table></table>"
ROBOTS = "User-agent: *\nDisallow: /download/\nDisallow: /search/\n"
PAGES = {
    "/robots.txt": ROBOTS,
    "/product/ms-dos": PRODUCT_MSDOS,
    "/product/ms-dos/331": RELEASE_331,
    "/product/ms-dos/50": RELEASE_50,
    "/product/windows-3/31": RELEASE_31,
}


class FakeSite:
    def __init__(self):
        self.calls = []

    def __call__(self, url):
        path = url[len(ww.SITE) :]
        self.calls.append(path)
        return PAGES[path]


def put(root, rel, data):
    path = os.path.join(root, *rel.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


class Parsing(unittest.TestCase):
    def test_wanted(self):
        wants = ww.parse_wanted(
            [
                "# comment",
                "",
                "https://winworldpc.com/product/ms-dos/622 | Microsoft MS-DOS 6.22 Plus Enhanced Tools (3.5).7z",
                "windows-3/wfw-311 | a.7z | b.7z",
                "/product/sunos",
            ]
        )
        self.assertEqual(
            [(w.product, w.release, w.names) for w in wants],
            [
                ("ms-dos", "622", ["Microsoft MS-DOS 6.22 Plus Enhanced Tools (3.5).7z"]),
                ("windows-3", "wfw-311", ["a.7z", "b.7z"]),
                ("sunos", "", []),
            ],
        )
        with self.assertRaises(ValueError):
            ww.parse_wanted(["a/b/c"])

    def test_product_releases_in_order_without_duplicates(self):
        self.assertEqual(ww.parse_product(PRODUCT_MSDOS, "ms-dos"), ["331", "50"])

    def test_release_rows(self):
        rows = ww.parse_release(RELEASE_331, "ms-dos", "331")
        self.assertEqual(len(rows), 2)
        d = rows[0]
        self.assertEqual(d.id, "40c2b855-aaaa")
        self.assertEqual(d.name, "Microsoft DOS 3.31 (3.5).7z")
        self.assertEqual(d.title, "Microsoft DOS 3.31 (3.5-720k)")
        self.assertEqual(d.version, "3.31")
        self.assertEqual(d.tags, ["Upgrade"])
        self.assertEqual(d.language, "English")
        self.assertEqual(d.arch, ["x86"])
        self.assertEqual(d.media, "3½ Floppy")
        self.assertEqual(d.size, "1.2MB")
        self.assertEqual((d.checksum, d.checksum_type), (DOS_SHA1, "sha1"))
        self.assertEqual(rows[1].checksum_type, "sha512")
        self.assertEqual(d.release_url, "https://winworldpc.com/product/ms-dos/331")
        self.assertEqual(d.download_url, "https://winworldpc.com/download/40c2b855-aaaa")


class Catalog(unittest.TestCase):
    def test_expands_products_marks_wanted_and_never_reads_downloads(self):
        site = FakeSite()
        fetch = ww.Fetcher(delay=0, opener=site)
        wants = ww.parse_wanted(["ms-dos", "windows-3/31 | Microsoft Windows 3.1 (3.10.103) (3.5-1.44mb)"])
        logs = []
        entries = ww.catalog(wants, fetch, log=logs.append)
        self.assertEqual(
            [d.name for d in entries if d.wanted],
            [
                "Microsoft DOS 3.31 (3.5).7z",
                "Microsoft DOS 3.31 [Compaq OEM] (3.5).7z",
                "Microsoft Windows 3.1 (3.10.103) (3.5).7z",  # matched by its link text
            ],
        )
        self.assertFalse(any(c.startswith("/download/") for c in site.calls))
        self.assertEqual(site.calls.count("/product/ms-dos/331"), 1)
        with self.assertRaises(PermissionError):
            fetch.get("/download/40c2b855-aaaa")

    def test_cache_is_reused(self):
        with tempfile.TemporaryDirectory() as cache:
            site = FakeSite()
            ww.Fetcher(cache, delay=0, opener=site).get("/product/ms-dos/331")
            site2 = FakeSite()
            page = ww.Fetcher(cache, delay=0, opener=site2).get("/product/ms-dos/331")
            self.assertEqual(page, RELEASE_331)
            self.assertNotIn("/product/ms-dos/331", site2.calls)


class Import(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.a = self.tmp.name
        self.entries = ww.parse_release(RELEASE_331, "ms-dos", "331") + ww.parse_release(RELEASE_31, "windows-3", "31")
        for d in self.entries:
            d.wanted = True
        put(self.a, "incoming/Microsoft DOS 3.31 (3.5).7z", DOS)
        put(self.a, "incoming/Microsoft DOS 3.31 (3.5)/DISK1.IMG", b"unpacked")
        put(self.a, "incoming/Microsoft DOS 3.31 [Compaq OEM] (3.5).7z", b"not what the site serves")
        put(self.a, "incoming/sub/Microsoft Windows 3.1 (3.10.103) (3.5).7z", WIN)
        put(self.a, "incoming/Microsoft Windows 3.1 (3.10.103) (3.5-1.44mb)/x.txt", b"x")
        put(self.a, "incoming/random.7z", b"r")
        put(self.a, "incoming/tool.zip", b"z")

    def tearDown(self):
        self.tmp.cleanup()

    def plan(self):
        return ww.plan_import(self.a, self.entries, "2026-12-12T00:00:00Z")

    def test_plan(self):
        plan = self.plan()
        self.assertEqual(
            [(s, d) for s, d, _, _ in plan.moves],
            [
                ("incoming/Microsoft DOS 3.31 (3.5).7z", "mirror/winworldpc/ms-dos/331/Microsoft DOS 3.31 (3.5).7z"),
                (
                    "incoming/sub/Microsoft Windows 3.1 (3.10.103) (3.5).7z",
                    "mirror/winworldpc/windows-3/31/Microsoft Windows 3.1 (3.10.103) (3.5).7z",
                ),
            ],
        )
        meta = plan.moves[0][3]
        self.assertEqual(meta["sha512"], hashlib.sha512(DOS).hexdigest())
        self.assertEqual(meta["checksum"], DOS_SHA1)
        self.assertEqual(meta["bytes"], len(DOS))
        self.assertEqual(meta["download_url"], "https://winworldpc.com/download/40c2b855-aaaa")
        self.assertNotIn("wanted", meta)
        self.assertEqual([s for s, _, _ in plan.mismatched], ["incoming/Microsoft DOS 3.31 [Compaq OEM] (3.5).7z"])
        self.assertEqual(plan.unknown, ["incoming/random.7z"])
        self.assertEqual(
            sorted((r, a) for r, _, a in plan.unpacked),
            [
                ("incoming/Microsoft DOS 3.31 (3.5)", "mirror/winworldpc/ms-dos/331/Microsoft DOS 3.31 (3.5).7z"),
                (
                    "incoming/Microsoft Windows 3.1 (3.10.103) (3.5-1.44mb)",
                    "mirror/winworldpc/windows-3/31/Microsoft Windows 3.1 (3.10.103) (3.5).7z",
                ),
            ],
        )

    def test_already_in_mirror_is_a_duplicate(self):
        put(self.a, "mirror/winworldpc/ms-dos/331/Microsoft DOS 3.31 (3.5).7z", DOS)
        plan = self.plan()
        self.assertEqual([s for s, _, _ in plan.duplicates], ["incoming/Microsoft DOS 3.31 (3.5).7z"])
        self.assertEqual(len(plan.moves), 1)

    def test_report_mentions_every_section(self):
        report = ww.write_report(self.plan())
        sections = ("To move into the mirror (2)", "Checksum differs", "Not in the catalog (1)", "Unpacked copies (2)")
        for text in sections:
            self.assertIn(text, report)

    @unittest.skipUnless(shutil.which("sh") and shutil.which("sha512sum"), "needs sh and sha512sum")
    def test_script_moves_writes_metadata_and_verifies(self):
        plan = self.plan()
        put(self.a, "mirror/winworldpc/keep.txt", b"")
        script = ww.write_script(plan, self.a, "now")
        # change one source after planning: it must be skipped, not moved
        put(self.a, "incoming/sub/Microsoft Windows 3.1 (3.10.103) (3.5).7z", b"changed")
        path = os.path.join(self.a, "run.sh")
        with open(path, "w", newline="\n") as f:
            f.write(script)
        out = subprocess.run(["sh", path], capture_output=True, text=True, check=True).stdout
        self.assertIn("skip (changed)", out)
        self.assertIn("moved 1, removed 0 duplicates, skipped 1", out)
        dst = os.path.join(self.a, "mirror", "winworldpc", "ms-dos", "331", "Microsoft DOS 3.31 (3.5).7z")
        self.assertTrue(os.path.isfile(dst))
        self.assertFalse(os.path.exists(os.path.join(self.a, "incoming", "Microsoft DOS 3.31 (3.5).7z")))
        with open(dst + ".json", encoding="utf-8") as f:
            self.assertEqual(json.load(f)["release"], "331")
        self.assertEqual(ww.verify(self.a), [])
        tsv = ww.index(self.a).splitlines()
        self.assertEqual(len(tsv), 2)
        self.assertTrue(tsv[1].startswith("ms-dos\t331\tMicrosoft DOS 3.31 (3.5).7z\t3.31"))


class Verify(unittest.TestCase):
    def test_problems(self):
        with tempfile.TemporaryDirectory() as a:
            m = "mirror/winworldpc/p/r/"
            put(a, "mirror/winworldpc/wanted.txt", b"p/r")
            put(a, m + "ok.7z", b"ok")
            put(a, m + "ok.7z.json", json.dumps({"bytes": 2, "sha512": hashlib.sha512(b"ok").hexdigest()}).encode())
            put(a, m + "bad.7z", b"bad")
            put(a, m + "bad.7z.json", json.dumps({"bytes": 3, "sha512": "0" * 128}).encode())
            put(a, m + "bare.7z", b"x")
            put(a, m + "gone.7z.json", b"{}")
            self.assertEqual(
                sorted(ww.verify(a)),
                [
                    "metadata without file: p/r/gone.7z.json",
                    "no metadata: p/r/bare.7z",
                    "sha512 differs: p/r/bad.7z",
                ],
            )
            self.assertEqual(
                sorted(ww.verify(a, full=False)),
                [
                    "metadata without file: p/r/gone.7z.json",
                    "no metadata: p/r/bare.7z",
                ],
            )


class Todo(unittest.TestCase):
    def test_lists_wanted_not_in_mirror(self):
        with tempfile.TemporaryDirectory() as a:
            entries = ww.parse_release(RELEASE_331, "ms-dos", "331")
            entries[0].wanted = entries[1].wanted = True
            put(a, "mirror/winworldpc/ms-dos/331/Microsoft DOS 3.31 (3.5).7z", DOS)
            self.assertEqual([d.name for d in ww.todo(a, entries)], ["Microsoft DOS 3.31 [Compaq OEM] (3.5).7z"])
            put(a, "incoming/x/microsoft dos 3.31 [compaq oem] (3.5).7z", b"waiting to be imported")
            self.assertEqual(ww.todo(a, entries), [])


if __name__ == "__main__":
    unittest.main()
