"""Project RETR0 - clean-room save editor for RR3 user-data files (`files/doc/*.2.dat`).

Written from documented behaviour (07_DOCUMENTATION/SAVE_SYSTEM_ANALYSIS.md SV-06..SV-28). Not EA code.

Container (SV-06..SV-09, SV-18): every byte XOR a 64-byte key that is read from the user's own
libRealRacing3.so at run time (ELF vaddr 0x52FA90). It is never stored in this file.
  header : u32be magic 0xABCFFCBA, u32be version, u32be total size, u32be name count, u32be field_b
  names  : interned name dictionary (kept byte for byte)
  table  : typed key/value table (u16be key, type byte, value)
  vector : u32be n, then n typed tables
  trailer: u8 XOR of all preceding plaintext bytes

Protected values (SV-28): a `<name>[EHV].nValue` value is stored as
  stored = real XOR FNV-1a-64(label) XOR 0xFFFF_FFFF_FFFF_FFFF
where `label` is the string the game gave the value when it was constructed (usually the member name, e.g.
`m_Balance`). 64-bit values are an 8-byte little-endian blob; 32-bit values are a varint int (low 32 bits).

Safety: this tool never writes in place. It reads one file and writes a NEW file, then re-reads the new file
and checks it parses and the edited values read back. Work on copies; back up `files/doc` and
`files/.depot/*.bak` before pushing anything to a device.

Usage:
  python -I retr0_save_editor.py <libRealRacing3.so> info <character.2.dat>
  python -I retr0_save_editor.py <libRealRacing3.so> set <in> <out> fame=3000 gold=500 rdollars=10000 mdollars=0
"""
import argparse
import re
import struct
import sys

KEY_VADDR, KEY_LEN, MAGIC = 0x52FA90, 64, 0xABCFFCBA
M64 = (1 << 64) - 1

# Protected values whose construction label differs from the member name (found in the constructor 0xd201dc).
LABEL_OVERRIDES = {"m_xp.m_amount[H]": "m_xpamount", "m_driverPoints.m_amount": "m_currentamount"}

CURRENCIES = {"gold": "m_Gold", "rdollars": "m_RDollars", "mdollars": "m_MDollars"}

# Player level thresholds (driver XP needed to REACH level L = LEVEL_XP[L-1]; level 0 starts at 0). Read from the
# running game's economy table (float array at economy+0xc8, lookup 0xd10a10; run 41) and checked against a real
# level-16 save (62,460 <= 64,220 < 69,900). Only the first 30 levels are kept here: enough to set up tests.
LEVEL_XP = (920, 1920, 3120, 4620, 6620, 9220, 12420, 16220, 20620, 25640, 30960, 36580, 42520, 48800, 55440,
            62460, 69900, 77780, 86120, 94960, 104320, 114240, 124740, 135860, 147640, 160120, 173340, 187340,
            201760, 216974)
MAX_LEVEL = len(LEVEL_XP) - 1


def level_start(level: int) -> int:
    return 0 if level <= 0 else LEVEL_XP[level - 1]


def fnv1a64(text: str) -> int:
    h = 0xCBF29CE484222325
    for b in text.encode("latin-1"):
        h = ((h ^ b) * 0x100000001B3) & M64
    return h


def protected_label(name: str, parent: str = "") -> str:
    """'m_CurrencyWallet.m_Gold.m_Balance[EHV].nValue' -> 'm_Balance' (or an override).
    Elements of a protected array ('IDX:3[EHV].nValue') use the array member's own name (`parent`)."""
    base = name.split("[EHV]")[0]
    if base in LABEL_OVERRIDES:
        return LABEL_OVERRIDES[base]
    if base.startswith("IDX:") and "." not in base and parent:
        return protected_label(parent + "[EHV]")
    return base.replace("IDX:[id].", "").split("[")[0].split(".")[-1]


def read_key(path: str) -> bytes:
    """The 64-byte XOR key from the user's own arm64 libRealRacing3.so, or from the RR3 APK that contains it
    (read in memory, nothing is extracted). ELF program headers only, no lief needed."""
    if path.lower().endswith(".apk"):
        import zipfile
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
        if p_type == 1 and p_vaddr <= KEY_VADDR < p_vaddr + p_filesz:
            off = p_offset + KEY_VADDR - p_vaddr
            return data[off:off + KEY_LEN]
    raise ValueError("key address not inside a loadable segment")


class _Reader:
    def __init__(self, d):
        self.d, self.p = d, 0

    def u8(self):
        v = self.d[self.p]; self.p += 1; return v

    def u16(self):
        v, = struct.unpack_from(">H", self.d, self.p); self.p += 2; return v

    def u32(self):
        v, = struct.unpack_from(">I", self.d, self.p); self.p += 4; return v

    def varint(self):
        shift = val = 0
        while True:
            b = self.u8()
            val |= (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                return val & 0xFFFFFFFF

    def cstr(self):
        start = self.p
        while self.d[self.p] > 1:
            self.p += 1
        s = self.d[start:self.p]
        return s, self.u8()

    def raw(self, n):
        v = self.d[self.p:self.p + n]; self.p += n; return v


def _varint(v: int) -> bytes:
    v &= 0xFFFFFFFF
    out = bytearray()
    while v >= 0x80:
        out.append((v & 0x7F) | 0x80); v >>= 7
    out.append(v)
    return bytes(out)


class Value:
    """One typed table entry. `type_byte` is kept so unchanged values re-serialise byte for byte."""
    __slots__ = ("key", "type_byte", "kind", "value")

    def __init__(self, key, type_byte, kind, value):
        self.key, self.type_byte, self.kind, self.value = key, type_byte, kind, value


def _read_table(r):
    out = []
    for _ in range(r.u32()):
        k = r.u16()
        if k & 0x8000:
            k = (k & 0x7FFF) | (r.u16() << 15)
        t = r.u8()
        kind = t & 7
        if kind == 0:
            out.append(Value(k, t, "bool", bool(t & 8)))
        elif kind == 1:
            if t & 0x80:
                v = r.varint()
                out.append(Value(k, t, "int", v - (1 << 32) if v & 0x80000000 else v))
            else:
                out.append(Value(k, t, "int", (t >> 3) - 1))
        elif kind == 2:
            out.append(Value(k, t, "float", r.raw(4)))
        elif kind == 3:
            s, term = r.cstr()
            out.append(Value(k, t, "str", (s, term)))
        elif kind == 4:
            out.append(Value(k, t, "varint", r.varint()))
        elif kind == 5:
            out.append(Value(k, t, "blob", r.raw(r.u32())))
        else:
            raise ValueError(f"unknown value kind {kind} at {r.p - 1:#x}")
    return out


def _write_table(tab):
    w = bytearray(struct.pack(">I", len(tab)))
    for v in tab:
        if v.key > 0x7FFE:                                   # SV-23: signed compare against 0x7ffe
            w += struct.pack(">HH", (v.key | 0x8000) & 0xFFFF, (v.key >> 15) & 0xFFFF)
        else:
            w += struct.pack(">H", v.key)
        w.append(v.type_byte)
        if v.kind == "int":
            if v.type_byte & 0x80:
                w += _varint(v.value)
        elif v.kind == "float":
            w += v.value
        elif v.kind == "str":
            w += v.value[0] + bytes([v.value[1]])
        elif v.kind == "varint":
            w += _varint(v.value)
        elif v.kind == "blob":
            w += struct.pack(">I", len(v.value)) + v.value
    return bytes(w)


class SaveFile:
    def __init__(self, data: bytes, key: bytes):
        self.key = key
        plain = self._xor(data)
        if len(plain) < 21 or struct.unpack_from(">I", plain, 0)[0] != MAGIC:
            raise ValueError("bad magic: not an RR3 user-data file (or wrong key)")
        if self._checksum(plain[:-1]) != plain[-1]:
            raise ValueError("checksum mismatch")
        r = _Reader(plain)
        self.magic, self.version, size, self.n_names, self.field_b = (r.u32() for _ in range(5))
        if size != len(plain):
            raise ValueError("size field does not match the file size")
        names_start = r.p
        self.names = {}
        for _ in range(self.n_names):
            name, flag = r.cstr()
            name = name.decode("latin-1")
            if flag == 0:
                self.names[r.varint()] = name
            else:
                for _ in range(r.varint()):
                    idx = r.varint() - 1
                    self.names[r.varint()] = f"{name}[{idx}]"
        self.names_raw = plain[names_start:r.p]
        self.table = _read_table(r)
        self.vector = [_read_table(r) for _ in range(r.u32())]
        if r.p != len(plain) - 1:
            raise ValueError("parse did not end at the checksum byte")
        self.ids = {}
        for i, n in self.names.items():
            self.ids.setdefault(n, i)
        # A varint value v links to child table vector[v - 1] (e.g. m_garage.m_cars -> its car list).
        self.parent = {}
        for ti, tab in enumerate([self.table] + self.vector):
            for v in tab:
                if v.kind == "varint" and 1 <= v.value <= len(self.vector):
                    self.parent.setdefault(v.value, (ti, self.names.get(v.key, "")))

    def _xor(self, data):
        k = self.key
        return bytes(c ^ k[i % KEY_LEN] for i, c in enumerate(data))

    @staticmethod
    def _checksum(b):
        x = 0
        for c in b:
            x ^= c
        return x

    def to_bytes(self) -> bytes:
        body = self.names_raw + _write_table(self.table) + struct.pack(">I", len(self.vector))
        body += b"".join(_write_table(t) for t in self.vector)
        size = 20 + len(body) + 1
        plain = struct.pack(">5I", self.magic, self.version, size, self.n_names, self.field_b) + body
        plain += bytes([self._checksum(plain)])
        return self._xor(plain)

    # ---- top-level values ----
    def _entry(self, name):
        k = self.ids.get(name)
        if k is None:
            raise KeyError(name)
        for v in self.table:
            if v.key == k:
                return v
        raise KeyError(name)

    def get(self, name):
        v = self._entry(name)
        return v.value

    def set_int(self, name, value: int):
        v = self._entry(name)
        if v.kind != "int":
            raise TypeError(f"{name} is {v.kind}, not int")
        if not -0x80000000 <= value <= 0xFFFFFFFF:
            raise ValueError(f"{name}: {value} does not fit in 32 bits")
        v.value = value
        v.type_byte = ((value + 1) << 3) | 1 if -1 <= value <= 14 else 0x81   # canonical form (C++ codec)

    def get_protected(self, name):
        v = self._entry(name)
        k = fnv1a64(protected_label(name)) ^ M64
        if v.kind == "blob" and len(v.value) == 8:
            return struct.unpack("<Q", v.value)[0] ^ k
        if v.kind == "int":
            return (v.value ^ k) & 0xFFFFFFFF
        raise TypeError(f"{name}: unexpected protected storage {v.kind}")

    def set_protected(self, name, value: int):
        v = self._entry(name)
        k = fnv1a64(protected_label(name)) ^ M64
        if v.kind == "blob" and len(v.value) == 8:
            if not 0 <= value <= M64:
                raise ValueError(f"{name}: {value} out of range")
            v.value = struct.pack("<Q", (value ^ k) & M64)
        elif v.kind == "int":
            if not 0 <= value <= 0xFFFFFFFF:
                raise ValueError(f"{name}: {value} out of range")
            stored = (value ^ k) & 0xFFFFFFFF
            self.set_int(name, stored - (1 << 32) if stored & 0x80000000 else stored)
        else:
            raise TypeError(f"{name}: unexpected protected storage {v.kind}")

    # ---- generic field access: every value in every table, addressed as "<table>:<key>" ----
    def tables(self):
        return [self.table] + self.vector

    def path_of(self, ti: int) -> str:
        """Readable location of table `ti` ('' = top level), e.g. 'm_lastPlayedEventRewards.m_nRewardGD'."""
        parts, seen = [], set()
        while ti and ti not in seen:
            seen.add(ti)
            pt, pname = self.parent.get(ti, (0, f"table{ti}"))
            parts.append(pname.replace("IDX:[id].", ""))
            ti = pt
        return " > ".join(reversed(parts))

    def _labels_for(self, ti, name):
        """Candidate construction labels. Array elements ('IDX:3[EHV]') take the array member's name; the link that
        owns such a table is not always the one numbered ti (m_nRewardGD's 10 values sit after its own link),
        so the neighbouring link's name is tried too. describe() keeps only a label that decodes plausibly."""
        base = name.split("[EHV]")[0]
        if not (base.startswith("IDX:") and "." not in base):
            out = [protected_label(name)]
        else:
            out = []
            for t in (ti, ti - 1):
                p = self.parent.get(t, (0, ""))[1].replace("IDX:[id].", "") if t else ""
                p = p.rsplit("[", 1)[0] if p.endswith("]") else p
                if p:
                    out.append(protected_label(name, p))
        # Some classes label values without the member prefix, capitalised: m_nCreditGain -> "CreditGain",
        # m_unsafeCredits -> "UnsafeCredits", m_creditsBanked -> "CreditsBanked" (LTS progression and goals).
        for lab in list(out):
            short = re.sub(r"^m_n?(?=[A-Za-z])", "", lab)
            if short != lab and short:
                out.append(short[0].upper() + short[1:])
        return out

    def _decode(self, ti, v, name):
        """(real value, label) for a protected value, or (None, None) when no candidate label gives a plausible value."""
        lim = 1 << 48 if v.kind == "blob" else 1 << 31
        for lab in self._labels_for(ti, name):
            k = fnv1a64(lab) ^ M64
            real = struct.unpack("<Q", v.value)[0] ^ k if v.kind == "blob" else (v.value ^ k) & 0xFFFFFFFF
            if real < lim:
                return real, lab
        return None, None

    def field(self, addr: str):
        ti, k = (int(x) for x in addr.split(":"))
        for v in self.tables()[ti]:
            if v.key == k:
                return ti, v
        raise KeyError(addr)

    def describe(self, ti, v) -> dict:
        name = self.names.get(v.key, f"#{v.key}")
        d = {"addr": f"{ti}:{v.key}", "table": self.path_of(ti), "name": name, "kind": v.kind, "protected": False}
        if "[EHV]" in name and (v.kind == "int" or (v.kind == "blob" and len(v.value) == 8)):
            real, lab = self._decode(ti, v, name)
            d.update(protected=True, value=real, editable=real is not None, bits=64 if v.kind == "blob" else 32)
            if real is None:
                d["note"] = "protected label unknown (read-only)"
        elif v.kind == "float":
            d.update(value=round(struct.unpack("<f", v.value)[0], 6), editable=True)
        elif v.kind == "str":
            d.update(value=v.value[0].decode("latin-1"), editable=False)
        elif v.kind == "blob":
            d.update(value=f"{len(v.value)} bytes", editable=False)
        elif v.kind == "varint":
            d.update(value=v.value, editable=False, note="link to a child table")
        else:
            d.update(value=v.value, editable=True)
        return d

    def fields(self, text: str = "", limit: int = 500):
        """Every value whose name or table path contains `text` (case-insensitive)."""
        text, out = text.lower(), []
        for ti, tab in enumerate(self.tables()):
            path = None
            for v in tab:
                name = self.names.get(v.key, "")
                if text:
                    path = path if path is not None else self.path_of(ti)
                    if text not in name.lower() and text not in path.lower():
                        continue
                out.append(self.describe(ti, v))
                if len(out) >= limit:
                    return out
        return out

    def set_field(self, addr: str, value):
        """Sets one value by address. Ints, bools, floats and decodable protected values only."""
        ti, v = self.field(addr)
        d = self.describe(ti, v)
        if not d.get("editable"):
            raise ValueError(f"{addr} ({d['name']}, {d['kind']}) is not editable")
        if d["protected"]:
            k = fnv1a64(self._decode(ti, v, d["name"])[1]) ^ M64
            value = int(value)
            if v.kind == "blob":
                if not 0 <= value < 1 << 48:
                    raise ValueError("protected 64-bit value out of range")
                v.value = struct.pack("<Q", (value ^ k) & M64)
            else:
                if not 0 <= value < 1 << 31:
                    raise ValueError("protected 32-bit value out of range")
                stored = (value ^ k) & 0xFFFFFFFF
                stored = stored - (1 << 32) if stored & 0x80000000 else stored
                v.value, v.type_byte = stored, ((stored + 1) << 3) | 1 if -1 <= stored <= 14 else 0x81
        elif v.kind == "bool":
            b = value if isinstance(value, bool) else str(value).strip().lower() in ("1", "true", "yes", "on")
            v.value, v.type_byte = b, 0x08 if b else 0x00
        elif v.kind == "float":
            v.value = struct.pack("<f", float(value))
        else:
            value = int(value)
            if not -0x80000000 <= value <= 0x7FFFFFFF:
                raise ValueError("int out of 32-bit range")
            v.value, v.type_byte = value, ((value + 1) << 3) | 1 if -1 <= value <= 14 else 0x81


# ---- containers that hold save files: the game's TempSaveGame bundle and the server's cloud-save blob ----
def split_bundle(data: bytes) -> dict:
    """TempSaveGame.dat: u32le 2, u32le n, n x {u32le len, name, u32le size, data} -> {name: bytes}."""
    if len(data) < 8:
        raise ValueError("too short for a save bundle")
    tag, n = struct.unpack_from("<II", data, 0)
    if tag != 2 or not 0 < n < 64:
        raise ValueError("not a save bundle")
    p, out = 8, {}
    for _ in range(n):
        ln, = struct.unpack_from("<I", data, p); p += 4
        name = data[p:p + ln].decode("latin-1"); p += ln
        size, = struct.unpack_from("<I", data, p); p += 4
        if p + size > len(data) or "/" in name or "\\" in name or name in ("", ".", ".."):
            raise ValueError("bad bundle entry")
        out[name] = data[p:p + size]; p += size
    if p != len(data):
        raise ValueError("trailing bytes after the bundle")
    return out


def unbox_cloud_save(data: bytes) -> bytes:
    """Server cloud-save blob: BinaryBlob box {u32le checksum, u32le type 1, u32le raw length, zlib}."""
    import zlib
    if len(data) < 12 or struct.unpack_from("<I", data, 4)[0] != 1:
        raise ValueError("not a compressed cloud-save blob")
    raw_len, = struct.unpack_from("<I", data, 8)
    raw = zlib.decompress(data[12:])
    if len(raw) != raw_len:
        raise ValueError("cloud-save length mismatch")
    return raw


# ---- player-facing summary and edits (character.2.dat) ----
def _wallet(c):
    return f"m_CurrencyWallet.{CURRENCIES[c]}."


def summary(save: SaveFile) -> dict:
    out = {"fame": save.get("m_xp.m_totalEarned") & 0xFFFFFFFF | (save.get("m_xp.m_totalEarned_highValue") << 32),
           "driver_level": save.get_protected("m_xp.m_currentDriverLevel[EHV].nValue"),
           "driver_xp": save.get_protected("m_xp.m_amount[H][EHV].nValue")}
    if 0 <= out["driver_level"] <= MAX_LEVEL:
        out["next_level_xp"] = level_start(out["driver_level"] + 1)
    try:
        out["drive_points"] = save.get_protected("m_driverPoints.m_amount[EHV].nValue")
        out["drive_points_max"] = save.get_protected("m_driverPoints.m_maximum[EHV].nValue")
    except KeyError:
        pass
    for c in CURRENCIES:
        p = _wallet(c)
        out[c] = {f: save.get_protected(f"{p}m_{f}[EHV].nValue")
                  for f in ("Balance", "TotalEarned", "TotalGifted", "TotalSpent", "TotalPurchased", "TotalAntiCheat")}
    return out


def set_fame(save: SaveFile, fame: int):
    """Total fame (Player Level comes from it, see SV-28). Plain value: low 32 bits + `_highValue`."""
    if not 0 <= fame < 1 << 63:
        raise ValueError("fame out of range")
    low = fame & 0xFFFFFFFF
    save.set_int("m_xp.m_totalEarned", low - (1 << 32) if low & 0x80000000 else low)
    save.set_int("m_xp.m_totalEarned_highValue", fame >> 32)


def set_level(save: SaveFile, level: int, xp: int = None):
    """Player level and driver XP together (SV-30). The XP loader (0xd20da8) treats m_currentDriverLevel as
    authoritative and rebuilds m_amount when the two disagree, so both are written, plus the progress bar value
    and the lifetime Fame Points counter (never lowered below the new XP)."""
    if not 0 <= level <= MAX_LEVEL:
        raise ValueError(f"level must be 0..{MAX_LEVEL}")
    lo, hi = level_start(level), level_start(level + 1)
    xp = lo if xp is None else xp
    if not lo <= xp < hi:
        raise ValueError(f"level {level} needs XP from {lo:,} to {hi - 1:,} (level {level + 1} starts at {hi:,})")
    save.set_protected("m_xp.m_currentDriverLevel[EHV].nValue", level)
    save.set_protected("m_xp.m_amount[H][EHV].nValue", xp)
    prog = save._entry("m_xp.m_currentDriverLevelProgress")
    prog.value = struct.pack("<f", (xp - lo) / (hi - lo))
    if summary(save)["fame"] < xp:
        set_fame(save, xp)


def set_currency(save: SaveFile, currency: str, balance: int):
    """Sets the balance and moves the difference into TotalGifted, so Balance = Earned + Gifted - Spent still holds
    (the identity every observed wallet satisfies)."""
    if balance < 0:
        raise ValueError("balance must be >= 0")
    p = _wallet(currency)
    old = save.get_protected(f"{p}m_Balance[EHV].nValue")
    gifted = save.get_protected(f"{p}m_TotalGifted[EHV].nValue") + (balance - old)
    if gifted < 0:
        raise ValueError(f"{currency}: lowering the balance below what was earned is not supported")
    save.set_protected(f"{p}m_Balance[EHV].nValue", balance)
    save.set_protected(f"{p}m_TotalGifted[EHV].nValue", gifted)


def apply_edits(save: SaveFile, edits: dict):
    """level / xp (player level and driver XP, set together), fame (lifetime Fame Points), gold, rdollars,
    mdollars, drive_points."""
    if "level" in edits or "xp" in edits:
        level = edits.get("level", summary(save)["driver_level"])
        set_level(save, level, edits.get("xp"))
    for k, v in edits.items():
        if k in ("level", "xp"):
            continue
        if k == "fame":
            set_fame(save, v)
        elif k in CURRENCIES:
            set_currency(save, k, v)
        elif k == "drive_points":
            if not 0 <= v <= 1000:
                raise ValueError("drive_points must be 0..1000")
            save.set_protected("m_driverPoints.m_amount[EHV].nValue", v)
        else:
            raise KeyError(f"unknown edit {k!r} (level, xp, fame, gold, rdollars, mdollars, drive_points)")


def edit_file(key: bytes, src: str, dst: str, edits: dict) -> dict:
    if src == dst:
        raise ValueError("refusing to overwrite the input file; write to a new path")
    save = SaveFile(open(src, "rb").read(), key)
    apply_edits(save, edits)
    out = save.to_bytes()
    check = summary(SaveFile(out, key))              # re-read the new bytes before anything is written
    for k, v in edits.items():
        if k in ("level", "xp"):
            k = "driver_level" if k == "level" else "driver_xp"
        got = check[k] if k in ("fame", "drive_points", "driver_level", "driver_xp") else check[k]["Balance"]
        if got != v:
            raise AssertionError(f"{k}: wrote {v}, read back {got}")
    with open(dst, "xb") as f:                       # never replaces an existing file
        f.write(out)
    return check


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("so", help="arm64 libRealRacing3.so (the key is read from it)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("info"); s.add_argument("file")
    s = sub.add_parser("set"); s.add_argument("src"); s.add_argument("dst"); s.add_argument("edits", nargs="+")
    a = ap.parse_args(argv)
    key = read_key(a.so)
    if a.cmd == "info":
        print(summary(SaveFile(open(a.file, "rb").read(), key)))
    else:
        edits = {}
        for e in a.edits:
            k, _, v = e.partition("=")
            edits[k.strip().lower()] = int(v)
        print(edit_file(key, a.src, a.dst, edits))


if __name__ == "__main__":
    sys.exit(main())
