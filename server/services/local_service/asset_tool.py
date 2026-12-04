"""Project RETR0 - asset tool for the server's CDN packs and the edited res.zip (control panel Assets page, run 55).

The game downloads its assets from cdn/rr3/live/<list>/<md5 of the list>.bin (ASSET_DOWNLOAD_PROTOCOL.md AD-01..AD-11).
The lists themselves (res/asset_list_*.txt) come from the edited res.zip in client/, which devices get copied into
files/apk/ and must keep the APK's res.zip length (AD-11; a stored padding entry absorbs the difference).

Every command prints ONE JSON object on stdout ({"ok": false, "error": ...} on failure).

  packs                          every list: entries, sizes, pack present/disabled, downloads seen in the CDN log
  verify <list>                  check the pack against its list: size, each entry's key, length and MD5
  disable <list> / enable <list> move the pack to cdn/rr3/disabled/ (the game then cannot download it) and back
  pack-files <list> [filter]     the files in one list
  pack-extract <list> <path> <out>      write one file from a pack (FMASZ1 entries are inflated)
  pack-replace <list> <path> <file>     put a new file into a pack: the list line gets the new MD5 and sizes, a new
                                        pack is written under the new list MD5 and the list goes into res.zip. The
                                        old pack stays on disk, so restoring the res.zip backup undoes the change.
  res-list [filter]              files in res.zip
  res-extract <name> <out>       write one file from res.zip
  res-replace <name> <file>      replace one file in res.zip (same total length; backup first)
  res-backups                    backups of res.zip, newest first
  res-restore <backup file name> put a backup back (the current one is backed up first)
  push-res <adb serial>          copy res.zip into the game's files on a device or the emulator (needs root)

Backups: backups/assets/res_zip/res_<time>_<why>.zip. Nothing here touches 00_ORIGINAL or the APKs.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
import zipfile
import zlib
from pathlib import Path

PAD_NAME = "res/retr0_padding.bin"
PKG = "com.ea.games.r3_row"
LIST_RE = re.compile(r"^asset_list_[A-Za-z0-9_\-]+$")


def djb2_key(path: str) -> int:
    """AD-06: djb2 over the path's signed bytes, modulo 0x106d643d."""
    h = 0x1505
    if not path:
        return h
    for b in path.encode("utf-8"):
        h = (h * 0x21 + (b - 256 if b > 127 else b)) & 0xFFFFFFFF
    return h % 0x106D643D


class Server:
    def __init__(self, root: Path):
        self.root = root
        self.res = root / "client" / "res.zip"
        self.live = root / "cdn" / "rr3" / "live"
        self.disabled = root / "cdn" / "rr3" / "disabled"
        self.backups = root / "backups" / "assets"
        self.log = root / "runtime" / "recorder" / "requests.jsonl"

    # ---- res.zip ----
    def zip(self) -> zipfile.ZipFile:
        return zipfile.ZipFile(self.res)

    def list_text(self, z: zipfile.ZipFile, name: str) -> bytes:
        return z.read(f"res/{name}.txt")

    @staticmethod
    def parse_list(text: bytes) -> list[dict]:
        out = []
        for line in text.decode("utf-8").split("\n"):
            if not line.strip():
                continue
            f = line.rstrip("\r").split("\t")
            out.append({"path": f[0], "md5": f[1], "stored": int(f[2]), "size": int(f[3])})
        return out

    def backup_res(self, why: str) -> Path:
        d = self.backups / "res_zip"
        d.mkdir(parents=True, exist_ok=True)
        dest = d / f"res_{time.strftime('%Y%m%d_%H%M%S')}_{why}.zip"
        shutil.copy2(self.res, dest)
        return dest

    def rebuild_res(self, changes: dict[str, bytes], why: str) -> dict:
        """Rewrite res.zip with some entries replaced, padded back to its current length (AD-11)."""
        cur = self.res.read_bytes()
        target = len(cur)
        src = zipfile.ZipFile(io.BytesIO(cur))
        names = set(src.namelist())
        for n in changes:
            if n not in names:
                raise ValueError(f"{n} is not in res.zip")

        def build(pad: int) -> bytes:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as dst:
                for info in src.infolist():
                    if info.filename == PAD_NAME:
                        continue
                    data = changes.get(info.filename)
                    if data is None:
                        data = src.read(info)
                    new = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                    new.external_attr = info.external_attr
                    new.compress_type = info.compress_type
                    dst.writestr(new, data, compress_type=info.compress_type,
                                 compresslevel=9 if info.compress_type == zipfile.ZIP_DEFLATED else None)
                if pad >= 0:
                    p = zipfile.ZipInfo(PAD_NAME, date_time=(2026, 1, 1, 0, 0, 0))
                    dst.writestr(p, b"\0" * pad, compress_type=zipfile.ZIP_STORED)
            return buf.getvalue()

        gap = target - len(build(0))
        if gap < 0:
            raise ValueError(f"the new res.zip would be {-gap:,} bytes larger than the game allows (padding used up)")
        out = build(gap)
        if len(out) != target:
            raise ValueError(f"length mismatch after padding: {len(out)} != {target}")
        if zipfile.ZipFile(io.BytesIO(out)).testzip():
            raise ValueError("zip test failed")
        backup = self.backup_res(why)
        tmp = self.res.with_suffix(".tmp")
        tmp.write_bytes(out)
        os.replace(tmp, self.res)
        return {"backup": backup.name, "padding_left": gap, "md5": hashlib.md5(out).hexdigest()}

    # ---- packs ----
    def pack_path(self, name: str, md5: str) -> tuple[Path | None, bool]:
        for base, disabled in ((self.live, False), (self.disabled, True)):
            p = base / name / f"{md5}.bin"
            if p.is_file():
                return p, disabled
        return None, False

    def downloads(self) -> dict[str, dict]:
        stats: dict[str, dict] = {}
        if not self.log.is_file():
            return stats
        rx = re.compile(r"^/+rr3/live/([^/]+)/([0-9a-f]{32})\.bin$")
        with open(self.log, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if "/rr3/live/" not in line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                m = rx.match(r.get("path", ""))
                if not m:
                    continue
                s = stats.setdefault(m.group(1), {"ok": 0, "missing": 0, "other": 0, "last": ""})
                st = r.get("status")
                s["ok" if st in (200, 206) else "missing" if st == 404 else "other"] += 1
                s["last"] = max(s["last"], r.get("time", ""))
        return stats


def check_list(name: str) -> str:
    if not LIST_RE.match(name):
        raise ValueError(f"not an asset list name: {name}")
    return name


def cmd_packs(s: Server, a) -> dict:
    dl = s.downloads()
    out = []
    with s.zip() as z:
        for n in sorted(z.namelist()):
            if not (n.startswith("res/asset_list_") and n.endswith(".txt")):
                continue
            name = n[4:-4]
            text = z.read(n)
            md5 = hashlib.md5(text).hexdigest()
            entries = Server.parse_list(text)
            expect = sum(e["stored"] + 8 for e in entries)
            p, disabled = s.pack_path(name, md5)
            size = p.stat().st_size if p else 0
            old = [f.name for d in (s.live / name, s.disabled / name) if d.is_dir() for f in d.glob("*.bin")
                   if f.name != f"{md5}.bin"]
            out.append({"list": name, "entries": len(entries), "bytes": expect, "md5": md5,
                        "state": "missing" if p is None else "disabled" if disabled else
                                 "ok" if size == expect else "wrong size",
                        "pack_bytes": size, "old_versions": len(old), "downloads": dl.get(name, {})})
    return {"packs": out}


def read_pack_entries(s: Server, name: str):
    with s.zip() as z:
        text = s.list_text(z, name)
    md5 = hashlib.md5(text).hexdigest()
    p, disabled = s.pack_path(name, md5)
    if p is None:
        raise ValueError(f"no pack {name}/{md5}.bin")
    return Server.parse_list(text), p, md5


def cmd_verify(s: Server, a) -> dict:
    name = check_list(a.args[0])
    entries, p, md5 = read_pack_entries(s, name)
    bad = []
    off = 0
    with open(p, "rb") as fh:
        for e in entries:
            fh.seek(off)
            head = fh.read(8)
            if len(head) < 8:
                bad.append({"path": e["path"], "problem": "pack ends early"})
                break
            key, length = struct.unpack("<II", head)
            data = fh.read(e["stored"])
            if key != djb2_key(e["path"]):
                bad.append({"path": e["path"], "problem": "key"})
            elif length != e["stored"]:
                bad.append({"path": e["path"], "problem": "length"})
            elif hashlib.md5(data).hexdigest() != e["md5"]:
                bad.append({"path": e["path"], "problem": "md5"})
            off += e["stored"] + 8
        fh.seek(0, 2)
        extra = fh.tell() - off
    return {"list": name, "entries": len(entries), "bad": bad[:200], "bad_count": len(bad), "extra_bytes": extra,
            "good": not bad and extra == 0}


def cmd_disable(s: Server, a, enable=False) -> dict:
    name = check_list(a.args[0])
    with s.zip() as z:
        md5 = hashlib.md5(s.list_text(z, name)).hexdigest()
    src = (s.disabled if enable else s.live) / name / f"{md5}.bin"
    dst = (s.live if enable else s.disabled) / name / f"{md5}.bin"
    if not src.is_file():
        raise ValueError(f"{name} is already {'on' if enable else 'off'} (or has no pack)")
    dst.parent.mkdir(parents=True, exist_ok=True)
    os.replace(src, dst)
    return {"list": name, "state": "ok" if enable else "disabled"}


def cmd_pack_files(s: Server, a) -> dict:
    name = check_list(a.args[0])
    q = (a.args[1] if len(a.args) > 1 else "").lower()
    with s.zip() as z:
        entries = Server.parse_list(s.list_text(z, name))
    rows = [dict(e, compressed=e["stored"] != e["size"]) for e in entries if q in e["path"].lower()]
    return {"list": name, "files": rows[:5000], "total": len(rows)}


def cmd_pack_extract(s: Server, a) -> dict:
    name, path, out = check_list(a.args[0]), a.args[1], Path(a.args[2])
    entries, p, _ = read_pack_entries(s, name)
    off = 0
    for e in entries:
        if e["path"] == path:
            with open(p, "rb") as fh:
                fh.seek(off + 8)
                blob = fh.read(e["stored"])
            data = zlib.decompress(blob[6:]) if blob[:6] == b"FMASZ1" else blob
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
            return {"list": name, "path": path, "out": str(out), "bytes": len(data)}
        off += e["stored"] + 8
    raise ValueError(f"{path} is not in {name}")


def cmd_pack_replace(s: Server, a) -> dict:
    name, path, new_file = check_list(a.args[0]), a.args[1], Path(a.args[2])
    content = new_file.read_bytes()
    with s.zip() as z:
        text = s.list_text(z, name)
    old_md5 = hashlib.md5(text).hexdigest()
    old_pack, disabled = s.pack_path(name, old_md5)
    if old_pack is None or disabled:
        raise ValueError(f"{name} has no pack that is on; turn it on first")
    lines = text.decode("utf-8").split("\n")
    idx = next((i for i, l in enumerate(lines) if l.split("\t")[0] == path), None)
    if idx is None:
        raise ValueError(f"{path} is not in {name}")
    f = lines[idx].rstrip("\r").split("\t")
    was_compressed = int(f[2]) != int(f[3])
    blob = b"FMASZ1" + zlib.compress(content, 6) if was_compressed else content   # AD-08 stored form
    f[1], f[2], f[3] = hashlib.md5(blob).hexdigest(), str(len(blob)), str(len(content))
    lines[idx] = "\t".join(f) + ("\r" if lines[idx].endswith("\r") else "")
    new_text = "\n".join(lines).encode("utf-8")
    new_md5 = hashlib.md5(new_text).hexdigest()
    entries = Server.parse_list(text)
    dest = s.live / name / f"{new_md5}.bin"
    tmp = dest.with_suffix(".tmp")
    off = 0
    with open(old_pack, "rb") as src, open(tmp, "wb") as dst:
        for i, e in enumerate(entries):
            if e["path"] == path:
                dst.write(struct.pack("<II", djb2_key(path), len(blob)))
                dst.write(blob)
            else:
                src.seek(off)
                dst.write(src.read(e["stored"] + 8))
            off += e["stored"] + 8
    os.replace(tmp, dest)
    res = s.rebuild_res({f"res/{name}.txt": new_text}, "pack_" + name[len("asset_list_"):][:40])
    return {"list": name, "path": path, "old_pack": f"{old_md5}.bin", "new_pack": f"{new_md5}.bin",
            "bytes": len(content), "stored": len(blob), **res}


def cmd_res_list(s: Server, a) -> dict:
    q = (a.args[0] if a.args else "").lower()
    with s.zip() as z:
        rows = [{"name": i.filename, "size": i.file_size, "packed": i.compress_size}
                for i in z.infolist() if q in i.filename.lower() and not i.filename.endswith("/")]
    return {"files": rows[:5000], "total": len(rows), "res_md5": hashlib.md5(s.res.read_bytes()).hexdigest()}


def cmd_res_extract(s: Server, a) -> dict:
    name, out = a.args[0], Path(a.args[1])
    with s.zip() as z:
        data = z.read(name)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    return {"name": name, "out": str(out), "bytes": len(data)}


def cmd_res_replace(s: Server, a) -> dict:
    name, new_file = a.args[0], Path(a.args[1])
    if name == PAD_NAME:
        raise ValueError("the padding entry cannot be replaced")
    if name.startswith("res/asset_list_"):
        raise ValueError("asset lists change with their packs: use the pack file replace instead")
    res = s.rebuild_res({name: new_file.read_bytes()}, "file")
    return {"name": name, "bytes": new_file.stat().st_size, **res}


def cmd_res_backups(s: Server, a) -> dict:
    d = s.backups / "res_zip"
    # copy2 keeps res.zip's own file time, so the time comes from the name (res_YYYYmmdd_HHMMSS_why.zip)
    files = sorted(d.glob("res_*.zip"), key=lambda p: p.name, reverse=True) if d.is_dir() else []
    return {"backups": [{"name": p.name, "bytes": p.stat().st_size, "made": p.name[4:19]} for p in files]}


def cmd_res_restore(s: Server, a) -> dict:
    src = s.backups / "res_zip" / Path(a.args[0]).name
    if not src.is_file():
        raise ValueError(f"no backup {src.name}")
    if src.stat().st_size != s.res.stat().st_size:
        raise ValueError("that backup has a different length from the current res.zip")
    backup = s.backup_res("before_restore")
    shutil.copy2(src, s.res)
    return {"restored": src.name, "backup": backup.name}


def adb_exe() -> str:
    sdk = Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk" / "platform-tools" / "adb.exe"
    return str(sdk) if sdk.is_file() else "adb"


def cmd_push_res(s: Server, a) -> dict:
    serial = a.args[0]
    adb = [adb_exe(), "-s", serial]

    def sh(cmd: str, root: bool) -> str:
        full = adb + ["shell", cmd] if not root or uid0 else adb + ["shell", "su 0 sh -c " + json.dumps(cmd)]
        r = subprocess.run(full, capture_output=True, text=True, timeout=110)
        return r.stdout.strip()

    uid0 = False
    uid0 = sh("id -u", False) == "0"
    uuid = sh("sm get-primary-storage-uuid", False)
    base = f"/mnt/expand/{uuid}/media/0" if uuid and uuid != "null" and "primary" not in uuid else "/data/media/0"
    target = f"{base}/Android/data/{PKG}/files/apk/res.zip"
    own = sh(f"stat -c '%u:%g %a' '{target}'", True).split()
    if len(own) != 2:
        raise ValueError(f"the game's res.zip was not found on {serial} (start the game once first)")
    want = hashlib.md5(s.res.read_bytes()).hexdigest()
    have = sh(f"md5sum '{target}'", True).split()[:1]
    if have == [want]:
        return {"serial": serial, "pushed": False, "md5": want, "note": "already the server's copy",
                **stale_res_files(s, sh, target.rsplit("/", 1)[0])}
    sh(f"am force-stop {PKG}", False)
    tmp = "/data/local/tmp/retr0_res.zip"
    r = subprocess.run(adb + ["push", str(s.res), tmp], capture_output=True, text=True, timeout=110)
    if r.returncode != 0:
        raise ValueError("adb push failed: " + (r.stderr or r.stdout).strip()[-300:])
    sh(f"cp {tmp} '{target}' && chown {own[0]} '{target}' && chmod {own[1]} '{target}' && "
       f"restorecon '{target}' 2>/dev/null; rm {tmp}", True)
    have = sh(f"md5sum '{target}'", True).split()[:1]
    if have != [want]:
        raise ValueError("copy check failed on the device")
    return {"serial": serial, "pushed": True, "md5": want, **stale_res_files(s, sh, target.rsplit("/", 1)[0])}


def stale_res_files(s: Server, sh, apk_dir: str) -> dict:
    """Platform.extractRes (Java) re-extracts a res.zip entry at launch only when the file is MISSING or its LENGTH
    differs from the entry (unless the APK's own checksum changed). An edited asset list usually keeps its length, so
    delete every extracted file whose MD5 differs from res.zip; the game extracts those again at its next start."""
    with s.zip() as z:
        want = {i.filename: hashlib.md5(z.read(i)).hexdigest() for i in z.infolist() if not i.filename.endswith("/")}
    have = {}
    for line in sh(f"cd '{apk_dir}' && find res -type f -exec md5sum {{}} +", True).splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2:
            have[parts[1].strip()] = parts[0]
    stale = sorted(n for n, m in want.items() if n in have and have[n] != m)
    for i in range(0, len(stale), 50):
        sh(f"cd '{apk_dir}' && rm -f " + " ".join(f"'{n}'" for n in stale[i:i + 50]), True)
    return {"stale_removed": stale}


COMMANDS = {"packs": cmd_packs, "verify": cmd_verify, "disable": cmd_disable,
            "enable": lambda s, a: cmd_disable(s, a, enable=True), "pack-files": cmd_pack_files,
            "pack-extract": cmd_pack_extract, "pack-replace": cmd_pack_replace, "res-list": cmd_res_list,
            "res-extract": cmd_res_extract, "res-replace": cmd_res_replace, "res-backups": cmd_res_backups,
            "res-restore": cmd_res_restore, "push-res": cmd_push_res}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[2]), help="server package folder")
    ap.add_argument("command", choices=sorted(COMMANDS))
    ap.add_argument("args", nargs="*")
    a = ap.parse_args()
    try:
        out = {"ok": True, **COMMANDS[a.command](Server(Path(a.root)), a)}
    except (ValueError, KeyError, OSError, IndexError, zlib.error, subprocess.SubprocessError) as e:
        out = {"ok": False, "error": str(e) or type(e).__name__}
    sys.stdout.write(json.dumps(out) + "\n")
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
