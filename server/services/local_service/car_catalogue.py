"""Project RETR0 - build the list of giftable cars from the user's own game files (no EA data is shipped).

Every car in RR3 14.0.1 has one data file `files/.depot/vehicles/data/<id>_<year>_<make_model>.bin.nct`
(VEHICLE_SYSTEM_ANALYSIS VH-01). The number is the car database id that a `type:car, id:<n>` gift uses (SP-18;
run 34 delivered id 383 = 383_2019_formula_e_envision_audi_e-tron_fe06). Only the FILE NAMES are read: nothing is
decrypted. The result is written to <sync data>/cars.json, which the sync service and the control panel read.

Usage:
  python -I car_catalogue.py --out runtime/sync_data/cars.json --from-device [--serial S]
  python -I car_catalogue.py --out runtime/sync_data/cars.json --from-folder <game files folder or vehicles/data>
Prints one JSON object ({"ok": true, "count": N, ...} or {"ok": false, "error": ...}).
"""
import argparse
import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path

PKG = "com.ea.games.r3_row"
DEVICE_DIR = f"/sdcard/Android/data/{PKG}/files/.depot/vehicles/data"
CAR_FILE = re.compile(r"^(\d{1,5})_(\d{4})_(.+)\.bin\.nct$")
SMALL = {"and", "of", "de", "la", "the", "von", "in", "for", "da", "del", "di", "le"}
UPPER = {"bmw", "amg", "gt", "gtr", "gts", "gto", "rs", "ss", "gt3", "gt4", "gte", "lm", "rsr", "srt", "svj", "sl",
         "slr", "rx", "nsx", "gtb", "dtm", "tt", "fe", "f1", "lmp1", "lmp2", "dpi", "imsa", "wrc", "usa", "uk", "v8",
         "v10", "v12", "hp", "xj", "cs", "csl", "gti", "sti", "srt-4", "gt-r", "rs3", "rs4", "rs5", "rs6", "rs7", "f40",
         "f50", "zl1", "z28", "z06", "zr1", "sls", "ls", "lt", "lfa", "mc", "sf90", "evo", "wtcc", "btcc", "irl", "gp",
         "rr", "ev", "jp", "lb", "vgt", "sto", "evo2", "zr", "r8", "r18", "e-tron"}


SPECIAL = {"mclaren": "McLaren", "e-tron": "e-tron", "devel": "Devel", "ktm": "KTM", "x-bow": "X-Bow",
           "mazda": "Mazda", "rx-7": "RX-7", "rx-8": "RX-8", "i8": "i8", "i20": "i20", "i30": "i30"}


def _part(p: str, first: bool) -> str:
    if p in SPECIAL:
        return SPECIAL[p]
    if p in UPPER or p in ("amr", "nascar", "rxc", "zb", "js", "rsr", "gtd", "gtlm", "ftype", "tcr", "rally1") \
            or (any(c.isdigit() for c in p) and len(p) <= 6) or (len(p) <= 2 and p not in SMALL):
        return p.upper()
    if p in SMALL and not first:
        return p
    return p[:1].upper() + p[1:]


def pretty(slug: str) -> str:
    """'formula_e_envision_audi_e-tron_fe06' -> 'Formula E Envision Audi e-tron FE06'."""
    words = []
    for i, w in enumerate(slug.split("_")):
        lead, core, tail = re.match(r"^(\(?)(.*?)(\)?)$", w).groups()
        if core in SPECIAL:
            t = SPECIAL[core]
        else:
            t = "-".join(_part(p, i == 0) for p in core.split("-"))
        words.append(lead + t + tail)
    return " ".join(words)


def catalogue(names) -> list[dict]:
    cars = {}
    for n in names:
        m = CAR_FILE.match(os.path.basename(n.strip()))
        if m:
            cid = int(m.group(1))
            cars[cid] = {"id": cid, "year": int(m.group(2)), "name": f"{m.group(2)} {pretty(m.group(3))}",
                         "file": m.group(0)}
    return [cars[k] for k in sorted(cars)]


def names_from_folder(folder: str) -> list[str]:
    f = Path(folder)
    for cand in (f, f / "vehicles" / "data", f / ".depot" / "vehicles" / "data", f / "files" / ".depot" / "vehicles" / "data"):
        if cand.is_dir() and any(CAR_FILE.match(p.name) for p in cand.iterdir()):
            return [p.name for p in cand.iterdir()]
    raise ValueError(f"no car data files (<id>_<year>_<name>.bin.nct) found in {folder}")


def pick_device(serial: str = None) -> str:
    """The given serial, else ANDROID_SERIAL, else the only emulator, else the only device."""
    if serial or os.environ.get("ANDROID_SERIAL"):
        return serial or os.environ["ANDROID_SERIAL"]
    r = subprocess.run(["adb", "devices"], capture_output=True, timeout=30)
    devs = [l.split()[0] for l in r.stdout.decode("utf-8", "replace").splitlines()[1:] if l.strip().endswith("device")]
    emus = [d for d in devs if d.startswith("emulator-")]
    if len(emus) == 1:
        return emus[0]
    if len(devs) == 1:
        return devs[0]
    raise ValueError("no single device connected: " + (", ".join(devs) or "none") + " (pass --serial)")


def names_from_device(serial: str = None) -> list[str]:
    cmd = ["adb", "-s", pick_device(serial), "shell", "ls", DEVICE_DIR]
    r = subprocess.run(cmd, capture_output=True, timeout=60)
    if r.returncode != 0:
        raise ValueError("adb could not list the game's car files: " + (r.stderr or r.stdout).decode("utf-8", "replace").strip())
    return r.stdout.decode("utf-8", "replace").split()


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build cars.json from the user's own RR3 game files")
    ap.add_argument("--out", required=True)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--from-device", action="store_true")
    src.add_argument("--from-folder")
    ap.add_argument("--serial")
    a = ap.parse_args(argv)
    try:
        names = names_from_device(a.serial) if a.from_device else names_from_folder(a.from_folder)
        cars = catalogue(names)
        if not cars:
            raise ValueError("no car data files found")
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        doc = {"source": "device" if a.from_device else str(a.from_folder),
               "built": datetime.datetime.now().isoformat(timespec="seconds"), "cars": cars}
        tmp = out.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, indent=1), encoding="utf-8")
        os.replace(tmp, out)
        print(json.dumps({"ok": True, "count": len(cars), "out": str(out), "first": cars[0], "last": cars[-1]}))
        return 0
    except (ValueError, OSError, subprocess.TimeoutExpired) as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
