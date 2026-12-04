"""Project RETR0 - server-hosted Weekly Time Trials: reschedule the game's own weekly time-trial series.

Clean-room tool written from documented behaviour (NETWORKING_ANALYSIS NW-95..NW-104). Not EA code. It works on the
user's own `data/events.dat.nct`; the 8-byte data key is read at run time from the user's own RR3 library/APK
(arm64 ELF vaddr 0x49C8F8) and is never stored.

events.dat (RC4-drop[133], NW-99 / VH-02), after decryption:
  * the limited-time-series (LTS) schedule section: u32 count, then per entry
      u32 series, u32 sub_type, i32 start, i32 end, u8 flag, i32 lead, 3 x lp-string, i32, 3 x u8, 6 x lp-string
    (lp-string = u32 length + bytes). The first of the three u8 is the Weekly Time Trial flag (definition +0x70,
    tested by the card's picker 0xc375a4): 384 series in 14.0.1. A WTT runs while start - lead <= now < end.
  * career streams (CareerStream.cpp 0xc6aa04): u32 id, lp title, u32 type (7 = LTS), ...
  * tiers (CareerTier.cpp 0xc6da90): lp name, lp text key, 5 x i32 (the 3rd is the stream id), u8,
    u32 car count, count x {u32 car id, u8}, ..., events (CareerEvent.cpp 0xc678b8: u32, u32, lp track, ...).
    A weekly time trial = one stream of ~15 tiers x 3 events, usually one car.

Schedule edits only change start/end of WTT entries (fixed-size fields). A car override rewrites the u32 car ids of
the series' tiers (fixed size). Nothing else in the file changes.
"""
import hashlib
import struct
import zipfile

NCT_KEY_VADDR, NCT_KEY_LEN, DROP = 0x49C8F8, 8, 0x85
WEEK = 7 * 86400


# ---------------------------------------------------------------- key and cipher
def read_elf_bytes(path: str, vaddr: int, length: int) -> bytes:
    """Bytes at a virtual address of the arm64 libRealRacing3.so, or of the RR3 APK that contains it."""
    if path.lower().endswith(".apk"):
        with zipfile.ZipFile(path) as z:
            data = z.read("lib/arm64-v8a/libRealRacing3.so")
    else:
        data = open(path, "rb").read()
    if data[:4] != b"\x7fELF" or data[4] != 2:
        raise ValueError("expected a 64-bit ELF (arm64 libRealRacing3.so)")
    phoff, = struct.unpack_from("<Q", data, 0x20)
    phentsize, phnum = struct.unpack_from("<HH", data, 0x36)
    for i in range(phnum):
        p_type, _, p_offset, p_vaddr, _, p_filesz = struct.unpack_from("<IIQQQQ", data, phoff + i * phentsize)
        if p_type == 1 and p_vaddr <= vaddr < p_vaddr + p_filesz:
            off = p_offset + vaddr - p_vaddr
            return data[off:off + length]
    raise ValueError("address not inside a loadable segment")


def rc4_drop(key: bytes, data: bytes) -> bytes:
    """RC4 with the first 133 keystream bytes discarded (symmetric: encrypts and decrypts)."""
    s = list(range(256)); j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) & 0xFF
        s[i], s[j] = s[j], s[i]
    i = j = 0
    for _ in range(DROP):
        i = (i + 1) & 0xFF; j = (j + s[i]) & 0xFF; s[i], s[j] = s[j], s[i]
    out = bytearray(len(data))
    for n, c in enumerate(data):
        i = (i + 1) & 0xFF; j = (j + s[i]) & 0xFF; s[i], s[j] = s[j], s[i]
        out[n] = c ^ s[(s[i] + s[j]) & 0xFF]
    return bytes(out)


# ---------------------------------------------------------------- parsing
class Events:
    def __init__(self, plain: bytes):
        if plain[:4] != b"RRCE":
            raise ValueError("not a decrypted events.dat (missing RRCE header; wrong key?)")
        self.data = bytearray(plain)
        self.section, self.entries = self._find_schedule()

    def _lp(self, p):
        n, = struct.unpack_from("<I", self.data, p)
        if n > 0x800:
            raise ValueError("string too long")
        return bytes(self.data[p + 4:p + 4 + n]), p + 4 + n

    def _entry(self, p):
        d = self.data
        series, sub, start, end = struct.unpack_from("<IIii", d, p)
        flag = d[p + 16]
        lead, = struct.unpack_from("<i", d, p + 17)
        q = p + 21
        strs = []
        for _ in range(3):
            s, q = self._lp(q); strs.append(s)
        variant, = struct.unpack_from("<i", d, q); q += 4
        b3 = bytes(d[q:q + 3]); q += 3
        tail = []
        for _ in range(6):
            s, q = self._lp(q); tail.append(s)
        if sub > 2 or flag > 1 or not (start == 0 or 1_000_000_000 < start < 2_100_000_000):
            raise ValueError("implausible schedule entry")
        return q, {"offset": p, "series": series, "sub_type": sub, "start": start, "end": end, "lead": lead,
                   "variant": variant, "wtt": b3[0] == 1, "flags": list(b3), "group": strs[0].decode("latin-1"),
                   "tail": [t.decode("latin-1") for t in tail]}

    def _find_schedule(self):
        """The LTS section is found by its first entry's group string 'limited_time_series' and then parsed
        end to end; its u32 count must match the number of entries that parse."""
        d = self.data
        pos = 0
        while True:
            x = d.find(b"\x13\x00\x00\x00limited_time_series", pos)
            if x < 0:
                raise ValueError("limited-time-series section not found")
            pos = x + 1
            start = x - 21 - 4                    # entry header (21 bytes) + the count before the first entry
            if start < 0:
                continue
            count, = struct.unpack_from("<I", d, start)
            if not 1 <= count <= 20000:
                continue
            try:
                p, entries = start + 4, []
                for _ in range(count):
                    p, e = self._entry(p); entries.append(e)
            except (ValueError, struct.error):
                continue
            return (start, p), entries

    # ---- catalogue
    def stream_title(self, sid: int) -> str:
        pat = struct.pack("<I", sid); pos = 0; d = self.data
        while True:
            x = d.find(pat, pos)
            if x < 0 or x >= self.section[0]:
                return ""
            pos = x + 1
            try:
                name, q = self._lp(x + 4)
                if name.startswith(b"LTS_") and struct.unpack_from("<I", d, q)[0] == 7:
                    return name.decode("latin-1")
            except (ValueError, struct.error):
                pass

    def tiers(self, sid: int, car_ids: set) -> list:
        """Tier headers of stream `sid`: found by the stream id in the tier header's 3rd int, a plausible car list
        (every id in `car_ids`) and two strings ending right before the ints. Returns car-list offsets and tracks."""
        d = self.data; pat = struct.pack("<i", sid); pos = 0; out = []
        while True:
            x = d.find(pat, pos)
            if x < 0 or x >= self.section[0]:
                return out
            pos = x + 1
            p2 = x - 8
            if p2 < 8 or p2 + 25 > len(d) or d[p2 + 20] > 1:
                continue
            cnt, = struct.unpack_from("<I", d, p2 + 21)
            if not 1 <= cnt <= 60:
                continue
            q, cars = p2 + 25, []
            for _ in range(cnt):
                cid, = struct.unpack_from("<I", d, q)
                if cid not in car_ids:
                    break
                cars.append((q, cid)); q += 5
            if len(cars) != cnt or not self._string_ends_at(p2):
                continue
            tracks = []
            try:
                r = q
                for _ in range(3):
                    _, r = self._lp(r)
                n_ev, = struct.unpack_from("<I", d, r); r += 4
                if 1 <= n_ev <= 10:
                    trk, _ = self._lp(r + 8)
                    tracks.append(trk.decode("latin-1"))
            except (ValueError, struct.error):
                pass
            out.append({"cars": cars, "tracks": tracks})

    def _string_ends_at(self, p):
        d = self.data
        for n in range(0, 201):
            q = p - 4 - n
            if q < 0:
                return False
            if struct.unpack_from("<I", d, q)[0] == n and all(32 <= c < 127 for c in d[q + 4:p]):
                return True
        return False

    def catalogue(self, car_names: dict) -> list:
        cars = set(car_names)
        out = []
        for e in self.entries:
            if not e["wtt"]:
                continue
            tiers = self.tiers(e["series"], cars)
            car_ids = sorted({c for t in tiers for _, c in t["cars"]})
            tracks = []
            for t in tiers:
                for tr in t["tracks"]:
                    if tr not in tracks:
                        tracks.append(tr)
            out.append({"series": e["series"], "title": self.stream_title(e["series"]),
                        "original_start": e["start"], "original_end": e["end"],
                        "cars": [{"id": c, "name": car_names.get(c, f"car {c}")} for c in car_ids],
                        "tracks": tracks, "tiers": len(tiers)})
        return out

    # ---- edits
    def apply_schedule(self, weeks: list, car_names: dict = None) -> list:
        """weeks: [{"series": id, "start": unix, "days": 7, "car": optional car id}]. Each listed WTT series gets
        that window (shown from start - its own lead); every other WTT keeps its original (past) dates. Windows
        must not overlap: the card shows one weekly time trial at a time."""
        by_series = {e["series"]: e for e in self.entries if e["wtt"]}
        spans = []
        for w in weeks:
            e = by_series.get(int(w["series"]))
            if e is None:
                raise ValueError(f"series {w['series']} is not a weekly time trial")
            s = int(w["start"]); end = s + int(w.get("days", 7)) * 86400
            if end <= s:
                raise ValueError("a week must have a positive length")
            spans.append((s, end, e, w))
        spans.sort(key=lambda t: t[0])
        for a, b in zip(spans, spans[1:]):
            if b[0] < a[1]:
                raise ValueError(f"weeks overlap: series {a[2]['series']} and {b[2]['series']}")
        done = []
        for s, end, e, w in spans:
            struct.pack_into("<ii", self.data, e["offset"] + 8, s, end)
            e["start"], e["end"] = s, end
            changed_cars = 0
            if w.get("car"):
                car = int(w["car"])
                if car_names is not None and car not in car_names:
                    raise ValueError(f"unknown car id {car}")
                for t in self.tiers(e["series"], set(car_names or {})):
                    for off, _ in t["cars"]:
                        struct.pack_into("<I", self.data, off, car); changed_cars += 1
            done.append({"series": e["series"], "start": s, "end": end, "car_slots_changed": changed_cars})
        return done

    def plain(self) -> bytes:
        return bytes(self.data)


def rotation(series: list, first_start: int, weeks: int, days: int = 7) -> list:
    """`weeks` back-to-back windows starting at `first_start`, cycling through `series` (each series used once:
    a schedule entry has one window)."""
    if len(series) < weeks:
        raise ValueError(f"only {len(series)} series for {weeks} weeks")
    return [{"series": series[k], "start": first_start + k * days * 86400, "days": days} for k in range(weeks)]


# ---------------------------------------------------------------- update delivery (ASSET_DOWNLOAD_PROTOCOL AD-01..08)
def djb2_key(path: str) -> int:
    h = 5381
    for b in path.encode("latin-1"):
        c = b - 256 if b > 127 else b
        h = (h * 33 + c) & 0xFFFFFFFF
    return h % 0x106D643D


def build_update(files: dict, version: str):
    """files: {"/data/events.dat.nct": bytes}. Returns (list_text, pack_bytes, info_bytes): the updates list in the
    game's format (`/path<TAB>md5<TAB>stored size<TAB>size`, first entry the .info stamp like EA's), and the CDN
    pack: per entry, in list order, u32 key (djb2 % 0x106d643d), u32 length, stored bytes (stored = the file)."""
    import zlib
    info = version.encode("ascii")
    entries = [("/asset_list_updates.info", info)] + sorted(files.items())
    lines, pack = [], bytearray()
    for path, blob in entries:
        # Large files go in the stored form "FMASZ1" + zlib (AD-08; level 6): a 14.5 MB events.dat as raw bytes
        # needs ~28 range requests and the game stopped after its first batch of 20 (run 43); compressed it fits.
        packed = b"FMASZ1" + zlib.compress(blob, 6)
        stored = packed if len(packed) < len(blob) else blob    # encrypted .nct files do not shrink: keep them raw
        md5 = hashlib.md5(stored).hexdigest()
        lines.append(f"{path}\t{md5}\t{len(stored)}\t{len(blob)}")
        pack += struct.pack("<II", djb2_key(path), len(stored)) + stored
    return ("\n".join(lines) + "\n").encode("ascii"), bytes(pack), info
