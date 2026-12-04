"""Project RETR0 - build the list of store packs from the user's own game files (no EA data is shipped).

RR3 defines every store pack in `files/.depot/data/stpks.bin.nct` (2,185 packs in 14.0.1, most of them car packs).
The sales the RETR0 server serves (SyncSales 10448, STORE_PRESERVATION_GRANTS SP-24) point store price slots at
these pack ids, so the server needs their names and contents. This tool decodes the file with the key read at run
time from the user's own APK (arm64 libRealRacing3.so; same method as SCRIPTS/nct_decode.py) and writes
<sync data>/packs.json. The key is never stored. With --rec it reads the recommended (VIP) rec packs instead,
`files/.depot/data/rcpks.bin.nct` (368 single-car packs, ids 1000000+, same format; SP-25), for recpacks.json.

Pack format (PackManager load 0x13f1318, Pack::Load 0x13ee200; SCRIPTS/pack_data_decode.py):
  u32 version 14, u32 count, then per pack: u32 id, str name, u32 n + n x u32 car id, u32 flag, u32 a, u32 b, u32 c,
  str image, str title, str third, u32, u32, u32   (str = u32 length + bytes)

Usage:
  python -I pack_catalogue.py --out runtime/sync_data/packs.json --apk client/apk/rr3_14.0.1_original.apk
                              (--from-device [--serial S] | --from-file <stpks.bin.nct>)
Prints one JSON object ({"ok": true, "count": N, ...} or {"ok": false, "error": ...}).
"""
import argparse
import datetime
import json
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

PKG = "com.ea.games.r3_row"
DEVICE_DIR = f"/sdcard/Android/data/{PKG}/files/.depot/data/"
LIB = "lib/arm64-v8a/libRealRacing3.so"
KEY_VADDR, KEY_LEN, DROP = 0x49C8F8, 8, 0x85


def read_key(apk: Path) -> bytes:
    """8-byte .nct key from the arm64 libRealRacing3.so inside the user's APK (ELF64 program headers, no lief)."""
    with zipfile.ZipFile(apk) as z:
        elf = z.read(LIB)
    if elf[:4] != b"\x7fELF" or elf[4] != 2:
        raise ValueError("not an ELF64 library")
    phoff, = struct.unpack_from("<Q", elf, 0x20)
    phentsize, phnum = struct.unpack_from("<HH", elf, 0x36)
    for i in range(phnum):
        p_type, _flags, off, vaddr, _pa, filesz = struct.unpack_from("<IIQQQQ", elf, phoff + i * phentsize)
        if p_type == 1 and vaddr <= KEY_VADDR < vaddr + filesz:
            o = off + KEY_VADDR - vaddr
            return elf[o:o + KEY_LEN]
    raise ValueError("key address not in a loadable segment")


def rc4_drop(key: bytes, data: bytes) -> bytes:
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key[i & 7]) & 0xFF
        s[i], s[j] = s[j], s[i]
    i = j = 0
    for _ in range(DROP):
        i = (i + 1) & 0xFF
        j = (j + s[i]) & 0xFF
        s[i], s[j] = s[j], s[i]
    out = bytearray(len(data))
    for n, c in enumerate(data):
        i = (i + 1) & 0xFF
        j = (j + s[i]) & 0xFF
        s[i], s[j] = s[j], s[i]
        out[n] = c ^ s[(s[i] + s[j]) & 0xFF]
    return bytes(out)


def parse_packs(data: bytes) -> list:
    p = 0

    def u32():
        nonlocal p
        v = struct.unpack_from("<i", data, p)[0]
        p += 4
        return v

    def s():
        nonlocal p
        n = u32()
        v = data[p:p + n].decode("utf-8", "replace")
        p += n
        return v

    version, count = u32(), u32()
    if version != 14:
        raise ValueError(f"pack file version {version}, expected 14")
    packs = []
    for _ in range(count):
        pk = {"id": u32(), "name": s()}
        pk["cars"] = [u32() for _ in range(u32())]
        u32()
        pk["a"], pk["b"], pk["c"] = u32(), u32(), u32()
        s()
        pk["title"] = s()
        s()
        u32(), u32(), u32()
        packs.append(pk)
    if p != len(data):
        raise ValueError(f"parsed {p} of {len(data)} bytes")
    return packs


def from_device(serial, name="stpks.bin.nct"):
    DEVICE_FILE = DEVICE_DIR + name
    cmd = ["adb"] + (["-s", serial] if serial else []) + ["exec-out", "cat", DEVICE_FILE]
    r = subprocess.run(cmd, capture_output=True, timeout=60)
    if r.returncode != 0 or len(r.stdout) < 16:
        raise RuntimeError("could not read " + DEVICE_FILE + " from the device: " + r.stderr.decode(errors="replace")[:200])
    return r.stdout


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build packs.json from the user's own stpks.bin.nct")
    ap.add_argument("--out", required=True)
    ap.add_argument("--apk", required=True, help="the user's original RR3 14.0.1 APK (for the decode key)")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--from-device", action="store_true")
    src.add_argument("--from-file")
    ap.add_argument("--serial")
    ap.add_argument("--rec", action="store_true", help="read rcpks.bin.nct (rec packs) instead of stpks.bin.nct")
    a = ap.parse_args(argv)
    try:
        raw = from_device(a.serial, "rcpks.bin.nct" if a.rec else "stpks.bin.nct") if a.from_device else Path(a.from_file).read_bytes()
        packs = parse_packs(rc4_drop(read_key(Path(a.apk)), raw))
        out = {"built": datetime.datetime.now().isoformat(timespec="seconds"),
               "source": "device" if a.from_device else a.from_file, "kind": "rec" if a.rec else "store",
               "packs": packs}
        dest = Path(a.out)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(".tmp")
        tmp.write_text(json.dumps(out, indent=0), encoding="utf-8")
        tmp.replace(dest)
        print(json.dumps({"ok": True, "count": len(packs), "with_cars": sum(1 for p in packs if p["cars"]),
                          "out": str(dest)}))
        return 0
    except Exception as e:  # noqa: BLE001 - reported to the control panel as JSON
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
