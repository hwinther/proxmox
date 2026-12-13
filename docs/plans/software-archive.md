# Plan: one software archive on the NAS

**State on 2026-12-12:** the dataset, its folders and both NFS exports exist, and the CI runner and the lab PVE node mount it read-only. `torrent/` holds 56 seeded torrents, `mirror/` two sources copied in as published. The inventory (step 3) has run; links (step 5) are next.

## Problem

OS images, install media and old software are spread over several places with overlapping copies:

| Where | Size (2026-12) |
|---|---|
| The CI runner's local lab data (`iso/`, `disks/`, a package mirror) | about 101 GB |
| The lab PVE node's local ISO storage | 63 ISOs, about 50 GB |
| The NAS's Proxmox NFS share | 92 ISOs, about 126 GB |
| A desktop archive of old OS media and old games | about 13 GB and 9 GB |

Some of it is seeded as torrents, some was downloaded by hand, and the lab tooling expects its own folder layout. Nothing says which copy is the original.

## Target

One dataset on the NAS, `primary/Software`, as the single place where files live:

```
Software/
  torrent/    written only by the seeding torrent client (one category, save path here)
  mirror/     other sources kept as they publish them, one folder per source (winworldpc/, ...)
  incoming/   staging: new files wait here until they are sorted
  os/         install media by OS family and version
  apps/       applications and SDKs
  drivers/    drivers, by hardware
  games/      games (not seeded)
  firmware/   PROMs, BIOS and option ROMs
  iso/        discs we make ourselves: a recipe per disc, and the few files that exist only there
```

- **Permissions:** NFSv4 ACL with `aclinherit=passthrough`. Every folder carries `owner@`, `group@` and `everyone@` (read) entries with the `fd` inherit flags; without them, files written over NFS took the mode the client asked for (770 from the torrent client) and the read-only readers could not open them.
- **Dataset:** zstd (level 3), atime off, record size 1M, dedup off, case sensitive, snapshot directory visible. Owner uid 1100, gid 1000, mode 775.
- **Duplicates** are relative symlinks to one copy, not ZFS dedup (its table costs RAM for every block of the pool and can't be undone without rewriting the data). A file under `torrent/` stays where the client seeds it; `os/` and the others link to it.
- **Sources stay as published:** `torrent/` and `mirror/<source>/` hold the original files (archives included) and nothing derived. `mirror/winworldpc/` is a limited mirror of WinWorld kept by `scripts/winworld_mirror.py`: `wanted.txt` lists the products and releases we want, `catalog.json` is what the site lists for them, and each download sits as the site serves it (`.7z`) in `<product>/<release>/`, named by the site's URL slugs, with a `.7z.json` next to it (download id and URL, version, language, media, the site's checksum, our sha512, import date). Files are downloaded by hand in a browser into `incoming/` (daily quota, and robots.txt disallows `/download/`); `import` matches them by name, checks them against the site's checksum and writes a script that moves them in. Unpacked copies are not kept in the mirror; the lab unpacks on demand. When a copy is kept, `torrent/` wins over `mirror/`, and both win over the sorted folders.
- **Unpacking on demand:** disk and CD images inside archives are not kept unpacked next to them. The lab unpacks one into its cache (keyed by sha256) when a VM needs it. A lasting unpacked copy under `os/` is a deliberate choice for media used often. Existing unpacked copies are compared with their archive's contents and removed when identical.
- **Our own discs** (drivers and tools for DOS and Windows 9x) are built from a recipe, `iso/<disc>/<disc>.recipe`, by `scripts/build_iso.py`. Each line names a folder on the disc and the archive file it comes from, packed or not. Files with no other home lie in `iso/<disc>/files/` in the disc's own layout.
- **Exports:** `torrent/` read-write for the storage network (no uid mapping: the client already writes as 1100:1000). The whole dataset read-only for the lab PVE node and the CI runner. The owner adds files over SMB.
- **Incomplete downloads** carry the client's `.!qB` extension (global setting); every tool below skips `*.!qB` and `.incomplete/`.
- **Consumers keep their own layout as a link tree** in front of the archive: the lab tooling (`wsh-lab mirror link/sync` in wsh-pve) builds the folder names it expects from links into `/mnt/software`, and PVE ISO storage gets a directory storage whose `template/iso/` holds links.
- **Caching:** the lab reads over NFS. If that turns out slow, FS-Cache (`fsc` mount option plus `cachefilesd`) on the readers, or a local sha256-keyed cache with expiry in `wsh-lab`.

## Steps

1. **Done:** dataset, folders and ownership; NFS export of `torrent/` and the client's mount (private-apps); torrents moved into the new category. Internet Archive items found elsewhere were re-added from IA's own `.torrent` after a full hash check (56 torrents in the category on 2026-12-12).
2. **Done:** read-only mount on the lab PVE node and the runner at `/mnt/software` (`ro,vers=4.2,noatime,_netdev,nofail`).
3. **Done, inventory (dry run):** `scripts/software_inventory.py` (`scan`, `plan`), a script that hashes the files in each place above (sha256, skipping `*.!qB` and `.incomplete/`), groups identical files, and proposes for each group one location under `Software/` plus the links that replace the other copies. It writes a report and changes nothing.
4. **Owner review** of the report, then copy the originals in over SMB, folder by folder.
5. **Link trees:** switch the lab tooling and the PVE ISO storage to links into `/mnt/software`, one consumer at a time, and check that each still finds its files. `software_inventory.py links` writes the script for one place: each copy the archive already has is replaced, under the same name, by a symlink to the archive's copy, after both files are hashed again. VM configs and the lab tooling keep their paths. A link never points into `incoming/`, which is only staging. On the runner, every lab container that reads the local data must also mount `/mnt/software` at the same path first, or the links dangle inside it.
   - First run (2026-12-12 report): the lab PVE node's local ISO storage, 31 files, about 40 GiB. The NAS's Proxmox share is on the same pool and other nodes don't mount the archive, so its copies (about 11 GiB) are deleted rather than linked. Its modern installers are not archive material and stay there.
6. **Clean-up:** only after step 5 works, and with the owner's yes for each place: remove the old local copies.

## Not in scope

- Seeding the games archive.
- Moving the NFS traffic of the lab hosts to the storage network (later, if it matters).
