"""Project RETR0 - save workspace for the server control panel: import, edit, export and push RR3 saves.

Every command prints one JSON object on stdout ({"ok": true, ...} or {"ok": false, "error": ...}); the control
panel reads it. Uses retr0_save_editor.py for the file format. Not EA code.

Folders (under the server package root):
  runtime/save_editor/work/       the save set being edited (copies; the panel edits only these)
  runtime/save_editor/imports/    every import or device pull, untouched, one folder each
  runtime/save_editor/exports/    exported sets
  backups/save_editor/            the device's saves, archived before every push

Commands:
  status                          what is loaded, with the character summary
  import <file|folder>            a .2.dat / .bak, a folder with doc/ or *.2.dat, a .tar backup, TempSaveGame.dat,
                                  or a server cloud-save blob (runtime/sync_data/cloudsave/<member>/<key>)
  pull                            copy the saves from the device (adb) into a new import and load it
  fields [filter] [--limit N]     list values (name, kind, value, protected, editable)
  set k=v ...                     fame, gold, rdollars, mdollars, drive_points
  set-field <table:key>=<value>   any editable value by address (see `fields`)
  revert                          reload the work set from the last import
  export [dir]                    copy the work set to a new folder
  push                            stop the game, archive the device saves, copy the work set to doc/ and .depot/*.bak
  backup [--out dir]              archive the device's saves as a .tar (import/install read it)
  install <file|folder|device:<serial>>
                                  put that save on the device (same checks and archive as push); the work set
                                  is left alone. device:<serial> copies another device's save (e.g. the emulator)
Use --serial <adb serial> to choose the device (default: the emulator).
"""
import argparse
import datetime as _dt
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import retr0_save_editor as ed  # noqa: E402

PKG = "com.ea.games.r3_row"
DEV_FILES = f"/sdcard/Android/data/{PKG}/files"
MAX_IMPORT = 64 * 1024 * 1024


class ToolError(Exception):
    pass


def _stamp():
    return _dt.datetime.now().strftime("%Y%m%d_%H%M%S")


class Workspace:
    def __init__(self, root: Path, key_source: str = None):
        self.root = root
        self.base = root / "runtime" / "save_editor"
        self.work, self.imports, self.exports = self.base / "work", self.base / "imports", self.base / "exports"
        self.device_backups = root / "backups" / "save_editor"
        self.key_source = key_source
        self._key = None

    # ---- key ----
    @property
    def key(self):
        if self._key is None:
            cands = [self.key_source] if self.key_source else [
                str(self.root / "client" / "apk" / "rr3_14.0.1_original.apk"),
                str(self.root / "client" / "lib" / "libRealRacing3.so")]
            for c in cands:
                if c and os.path.isfile(c):
                    self._key = ed.read_key(c)
                    return self._key
            raise ToolError("no RR3 library or APK found to read the save key from (client\\apk\\rr3_14.0.1_original.apk)")
        return self._key

    # ---- recognising save files ----
    def _valid(self, data: bytes) -> bool:
        try:
            ed.SaveFile(data, self.key)
            return True
        except Exception:
            return False

    def _collect(self, src: Path) -> dict:
        """{save file name: bytes} for every valid save found in `src`."""
        found = {}
        self.bak_only = set()      # saves found only as a .depot/*.bak (no doc/ copy): pushed back only there

        def add(name, data):
            name = os.path.basename(name)
            bak = name.endswith(".bak")
            if bak:
                name = name[:-4]
            if name.endswith(".dat") and name not in found and len(data) <= MAX_IMPORT and self._valid(data):
                found[name] = data
                if bak:
                    self.bak_only.add(name)

        if src.is_dir():
            files = sorted(src.rglob("*"))
            # prefer doc/ over .depot/ backups when both are present
            files.sort(key=lambda p: (p.name.endswith(".bak"), str(p)))
            for p in files:
                if p.is_file() and (p.name.endswith(".2.dat") or p.name.endswith(".2.dat.bak")):
                    if p.stat().st_size <= MAX_IMPORT:
                        add(p.name, p.read_bytes())
            return found
        if not src.is_file():
            raise ToolError(f"not found: {src}")
        if src.stat().st_size > MAX_IMPORT:
            raise ToolError("file too large to be a save")
        data = src.read_bytes()
        if tarfile.is_tarfile(str(src)):
            with tarfile.open(str(src)) as t:
                members = sorted((m for m in t.getmembers() if m.isfile()), key=lambda m: (m.name.endswith(".bak"), m.name))
                for m in members:
                    if m.name.endswith(".2.dat") or m.name.endswith(".2.dat.bak"):
                        add(m.name, t.extractfile(m).read())
            return found
        for unwrap in (lambda d: d, ed.unbox_cloud_save):
            try:
                inner = unwrap(data)
                for name, blob in ed.split_bundle(inner).items():
                    add(name, blob)
                if found:
                    return found
            except Exception:
                pass
        add(src.name if src.name.endswith((".dat", ".bak")) else "character.2.dat", data)
        return found

    def _load_set(self, files: dict, source: str):
        if "character.2.dat" not in files:
            raise ToolError("no character.2.dat among the imported files (found: " + ", ".join(sorted(files)) + ")")
        base = f"{_stamp()}_{_safe(source)}"
        dest, n = self.imports / base, 1
        while dest.exists():
            n += 1
            dest = self.imports / f"{base}_{n}"
        dest.mkdir(parents=True)
        for n, d in files.items():
            (dest / n).write_bytes(d)
        (dest / "source.json").write_text(json.dumps({"source": source, "files": sorted(files)}), encoding="utf-8")
        self._fill_work(dest)
        return dest

    def _fill_work(self, from_dir: Path):
        if self.work.exists():
            shutil.rmtree(self.work)
        self.work.mkdir(parents=True)
        for p in from_dir.iterdir():
            if p.name.endswith(".2.dat"):
                shutil.copy2(p, self.work / p.name)
        meta = json.loads((from_dir / "source.json").read_text(encoding="utf-8"))
        meta.update(import_dir=str(from_dir), loaded=_dt.datetime.now().isoformat(timespec="seconds"), changes=[])
        self._write_meta(meta)

    def _meta(self):
        p = self.work / "workspace.json"
        if not p.exists():
            raise ToolError("no save loaded: import a file or pull from the device first")
        return json.loads(p.read_text(encoding="utf-8"))

    def _write_meta(self, meta):
        (self.work / "workspace.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")

    def _character(self):
        self._meta()
        return ed.SaveFile((self.work / "character.2.dat").read_bytes(), self.key)

    def _save_character(self, save, change):
        out = save.to_bytes()
        ed.SaveFile(out, self.key)                                   # re-read before replacing the work copy
        tmp = self.work / "character.2.dat.tmp"
        tmp.write_bytes(out)
        os.replace(tmp, self.work / "character.2.dat")
        meta = self._meta()
        meta["changes"].append(change)
        self._write_meta(meta)

    # ---- commands ----
    def status(self):
        try:
            meta = self._meta()
        except ToolError:
            return {"loaded": False}
        s = self._character()
        files = sorted(p.name for p in self.work.iterdir() if p.name.endswith(".2.dat"))
        return {"loaded": True, "source": meta["source"], "loaded_at": meta["loaded"], "files": files,
                "changes": meta["changes"], "summary": ed.summary(s), "work_dir": str(self.work)}

    def import_(self, path):
        src = Path(path)
        files = self._collect(src)
        if not files:
            raise ToolError("no RR3 save files found in " + str(src))
        dest = self._load_set(files, src.name)
        return {"imported": sorted(files), "import_dir": str(dest), **self.status()}

    def fields(self, text, limit):
        s = self._character()
        rows = s.fields(text or "", limit)
        return {"count": len(rows), "fields": rows}

    def set(self, edits):
        s = self._character()
        ed.apply_edits(s, edits)
        self._save_character(s, {"set": edits})
        return self.status()

    def set_field(self, addr, value):
        s = self._character()
        before = s.describe(*s.field(addr))
        wallet = {f"{ed._wallet(c)}m_Balance[EHV].nValue": c for c in ed.CURRENCIES}
        if before["table"] == "" and before["name"] in wallet:
            ed.set_currency(s, wallet[before["name"]], int(value))   # keeps Balance = Earned + Gifted - Spent
        else:
            s.set_field(addr, value)
        after = s.describe(*s.field(addr))
        self._save_character(s, {"field": addr, "name": after["name"], "from": before.get("value"), "to": after.get("value")})
        return {"field": after, **self.status()}

    def revert(self):
        meta = self._meta()
        self._fill_work(Path(meta["import_dir"]))
        return self.status()

    def export(self, dest=None):
        self._meta()
        d = Path(dest) if dest else self.exports / _stamp()
        d.mkdir(parents=True, exist_ok=True)
        written = []
        for p in self.work.iterdir():
            if p.name.endswith(".2.dat"):
                if (d / p.name).exists():
                    raise ToolError(f"{d / p.name} already exists; choose an empty folder")
                shutil.copy2(p, d / p.name); written.append(p.name)
        return {"export_dir": str(d), "files": sorted(written)}

    # ---- device ----
    def _adb(self, serial, *args, binary=False, timeout=60):
        cmd = ["adb"] + (["-s", serial] if serial else []) + list(args)
        r = subprocess.run(cmd, capture_output=True, timeout=timeout)
        if r.returncode != 0:
            raise ToolError("adb " + " ".join(args[:2]) + " failed: " + (r.stderr or r.stdout).decode("utf-8", "replace").strip())
        return r.stdout if binary else r.stdout.decode("utf-8", "replace")

    def _device(self, serial):
        if serial:
            return serial
        out = self._adb(None, "devices")
        devs = [l.split()[0] for l in out.splitlines()[1:] if l.strip().endswith("device")]
        emus = [d for d in devs if d.startswith("emulator-")]
        if len(emus) == 1:
            return emus[0]
        if len(devs) == 1:
            return devs[0]
        raise ToolError("no single device: " + (", ".join(devs) or "none connected") + " (pass --serial)")

    def _root(self, serial):
        if self._adb(serial, "shell", "id", "-u").strip() == "0":
            return
        self._adb(serial, "root")
        self._adb(serial, "wait-for-device", timeout=30)
        if self._adb(serial, "shell", "id", "-u").strip() != "0":
            raise ToolError("adb is not root on this device (needed to read and write the game's save folder)")

    def _files_dir(self, serial):
        """The game's files folder on its real storage. /sdcard goes through sdcardfs on older Android (Android 8 on
        the K1) and shows made-up owners there, so read and write the folder behind it: /data/media/0, or
        /mnt/expand/<uuid>/media/0 when the device uses adopted storage."""
        uuid = self._adb(serial, "shell", "sm", "get-primary-storage-uuid").strip()
        base = f"/mnt/expand/{uuid}/media/0" if uuid and uuid != "null" and "primary" not in uuid else "/data/media/0"
        d = f"{base}/Android/data/{PKG}/files"
        if self._adb(serial, "shell", f"[ -f {d}/doc/character.2.dat ] && echo yes || true").strip() != "yes":
            d = DEV_FILES
        return d

    def _device_tar(self, serial):
        data = self._adb(serial, "exec-out", f"cd {self._files_dir(serial)} && tar -cf - doc .depot/*.2.dat.bak 2>/dev/null",
                         binary=True, timeout=120)
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            if not any(m.name.endswith("character.2.dat") for m in t.getmembers()):
                raise ToolError("the device has no doc/character.2.dat (is the game installed and started once?)")
        return data

    def pull(self, serial):
        serial = self._device(serial)
        self._root(serial)
        data = self._device_tar(serial)
        tmp = self.base / "pull.tar"
        self.base.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(data)
        try:
            files = self._collect(tmp)
        finally:
            tmp.unlink()
        dest = self._load_set(files, "device " + serial)
        return {"pulled": sorted(files), "import_dir": str(dest), **self.status()}

    def push(self, serial):
        meta = self._meta()
        self.bak_only = set()
        files = {p.name: p.read_bytes() for p in sorted(self.work.iterdir()) if p.name.endswith(".2.dat")}
        out = self._push_files(serial, files)
        meta.setdefault("pushes", []).append({"to": out["device"], "at": _dt.datetime.now().isoformat(timespec="seconds"),
                                              "backup": out["device_backup"]})
        self._write_meta(meta)
        return out

    def backup(self, serial, out_dir=None):
        """Archive the device's saves (doc/ and .depot/*.2.dat.bak) as a .tar that `import` and `install` read."""
        serial = self._device(serial)
        self._root(serial)
        d = Path(out_dir) if out_dir else self.device_backups
        d.mkdir(parents=True, exist_ok=True)
        dest = d / f"device_saves_{_safe(serial)}_{_stamp()}.tar"
        dest.write_bytes(self._device_tar(serial))
        return {"device": serial, "backup": str(dest), "files": sorted(self._collect(dest))}

    def install(self, path, serial):
        """Put a save from a file, folder, .tar or another device ("device:<serial>") on the device, leaving the
        editor's work set alone. Every file is checked to be an RR3 save first; the device's saves are archived."""
        if path.startswith("device:"):
            src = self._device(path[7:] or None)
            self._root(src)
            tmp = self.base / "install_pull.tar"
            self.base.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(self._device_tar(src))
            try:
                files = self._collect(tmp)
            finally:
                tmp.unlink()
        else:
            files = self._collect(Path(path))
        if "character.2.dat" not in files:
            raise ToolError("no character.2.dat among the save files found in " + path +
                            (" (found: " + ", ".join(sorted(files)) + ")" if files else ""))
        return {"source": path, **self._push_files(serial, files)}

    def _push_files(self, serial, files):
        for name, data in files.items():
            ed.SaveFile(data, self.key)                            # never push anything that does not parse
        serial = self._device(serial)
        self._root(serial)
        self._adb(serial, "shell", "am", "force-stop", PKG)
        self.device_backups.mkdir(parents=True, exist_ok=True)
        backup = self.device_backups / f"device_saves_{_safe(serial)}_{_stamp()}.tar"
        backup.write_bytes(self._device_tar(serial))
        fdir = self._files_dir(serial)
        owner, _, mode = self._adb(serial, "shell", "stat", "-c", "'%u:%g %a'", f"{fdir}/doc/character.2.dat").strip().partition(" ")
        if not owner.replace(":", "").isdigit() or not mode.isdigit():
            raise ToolError("could not read the save folder's owner: " + owner)
        pushed = []
        for name, data in sorted(files.items()):
            local = self.base / f"push_{name}"
            local.write_bytes(data)
            tmp = f"/data/local/tmp/retr0_{name}"
            try:
                self._adb(serial, "push", str(local), tmp)
            finally:
                local.unlink()
            targets = ([] if name in getattr(self, "bak_only", ()) else [f"{fdir}/doc/{name}"]) + [f"{fdir}/.depot/{name}.bak"]
            script = " && ".join([f"cp {tmp} {t}" for t in targets] +
                                 [f"chown {owner} {t} && chmod {mode} {t}" for t in targets] + [f"rm {tmp}"])
            self._adb(serial, "shell", script)
            pushed.append(name)
        return {"pushed": pushed, "device": serial, "device_backup": str(backup)}


def _safe(text):
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in text)[:40]


def main(argv=None):
    ap = argparse.ArgumentParser(description="RETR0 save workspace (JSON output)")
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[2]), help="server package folder")
    ap.add_argument("--key-source", help="libRealRacing3.so or RR3 APK to read the save key from")
    ap.add_argument("--serial", help="adb device serial")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    s = sub.add_parser("import"); s.add_argument("path")
    sub.add_parser("pull")
    s = sub.add_parser("fields"); s.add_argument("filter", nargs="?", default=""); s.add_argument("--limit", type=int, default=400)
    s = sub.add_parser("set"); s.add_argument("edits", nargs="+")
    s = sub.add_parser("set-field"); s.add_argument("assignment")
    sub.add_parser("revert")
    s = sub.add_parser("export"); s.add_argument("dir", nargs="?")
    sub.add_parser("push")
    s = sub.add_parser("backup"); s.add_argument("--out")
    s = sub.add_parser("install"); s.add_argument("path")
    a = ap.parse_args(argv)
    w = Workspace(Path(a.root), a.key_source)
    try:
        if a.cmd == "status":
            out = w.status()
        elif a.cmd == "import":
            out = w.import_(a.path)
        elif a.cmd == "pull":
            out = w.pull(a.serial)
        elif a.cmd == "fields":
            out = w.fields(a.filter, a.limit)
        elif a.cmd == "set":
            edits = {}
            for e in a.edits:
                k, _, v = e.partition("=")
                edits[k.strip().lower()] = int(v.replace(",", "").strip())
            out = w.set(edits)
        elif a.cmd == "set-field":
            addr, _, v = a.assignment.partition("=")
            out = w.set_field(addr.strip(), v.strip())
        elif a.cmd == "revert":
            out = w.revert()
        elif a.cmd == "export":
            out = w.export(a.dir)
        elif a.cmd == "backup":
            out = w.backup(a.serial, a.out)
        elif a.cmd == "install":
            out = w.install(a.path, a.serial)
        else:
            out = w.push(a.serial)
        print(json.dumps({"ok": True, **out}))
        return 0
    except (ToolError, ValueError, KeyError, TypeError, OSError, subprocess.TimeoutExpired) as e:
        print(json.dumps({"ok": False, "error": str(e).strip("'\"")}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
