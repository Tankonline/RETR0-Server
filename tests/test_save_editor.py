"""Tests for the RETR0 save editor, on SYNTHETIC files only (random key, invented values; no EA data)."""
import os
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "tools" / "save_editor"))
import retr0_save_editor as ed  # noqa: E402

KEY = bytes(range(7, 7 + 64))
M64 = (1 << 64) - 1


def _varint(v):
    return ed._varint(v)


def _protected64(label, real):
    return struct.pack("<Q", real ^ ed.fnv1a64(label) ^ M64)


def build_character(fame=3060, level=0, wallets=None):
    """A minimal character-like file: the names and value kinds the editor touches, plus a few extras."""
    wallets = wallets or {"m_Gold": (741, 3, 738, 0), "m_RDollars": (1000, 1000, 0, 0), "m_MDollars": (5, 5, 0, 0)}
    names, table = [], []

    def add(name, type_byte, payload=b""):
        i = len(names) + 1
        names.append(name.encode() + b"\x00" + _varint(i))
        table.append(struct.pack(">H", i) + bytes([type_byte]) + payload)

    def add_int(name, v):
        if -1 <= v <= 14:
            add(name, ((v + 1) << 3) | 1)
        else:
            add(name, 0x81, _varint(v))

    add_int("serialiserVersion", 34)
    add_int("m_xp.m_totalEarned", fame)
    add_int("m_xp.m_totalEarned_highValue", 0)
    add("m_xp.m_amount[H][EHV].nValue", 5, struct.pack(">I", 8) + _protected64("m_xpamount", 0))
    stored_level = (level ^ ed.fnv1a64("m_currentDriverLevel") ^ M64) & 0xFFFFFFFF
    add("m_xp.m_currentDriverLevel[EHV].nValue", 0x81, _varint(stored_level))
    add("m_xp.m_currentDriverLevelProgress", 2, struct.pack("<f", 0.0))
    add("m_bQuestsUnlocked", 0x08)
    add("m_name", 3, b"RETR0\x00")
    for cur, (bal, earned, gifted, spent) in wallets.items():
        for field, val in (("Balance", bal), ("TotalEarned", earned), ("TotalGifted", gifted), ("TotalSpent", spent),
                           ("TotalPurchased", 0), ("TotalAntiCheat", 0)):
            add(f"m_CurrencyWallet.{cur}.m_{field}[EHV].nValue", 5,
                struct.pack(">I", 8) + _protected64(f"m_{field}", val))
    body = b"".join(names) + struct.pack(">I", len(table)) + b"".join(table) + struct.pack(">I", 0)
    plain = struct.pack(">5I", ed.MAGIC, 5, 20 + len(body) + 1, len(names), 99) + body
    x = 0
    for c in plain:
        x ^= c
    plain += bytes([x])
    return bytes(c ^ KEY[i % 64] for i, c in enumerate(plain))


def test_round_trip_is_byte_identical():
    data = build_character()
    assert ed.SaveFile(data, KEY).to_bytes() == data


def test_summary_decodes_protected_and_plain_values():
    s = ed.summary(ed.SaveFile(build_character(fame=3060, level=4), KEY))
    assert s["fame"] == 3060 and s["driver_level"] == 4 and s["driver_xp"] == 0
    assert s["gold"]["Balance"] == 741 and s["gold"]["TotalGifted"] == 738


def test_label_rules():
    assert ed.protected_label("m_CurrencyWallet.m_Gold.m_Balance[EHV].nValue") == "m_Balance"
    assert ed.protected_label("m_xp.m_amount[H][EHV].nValue") == "m_xpamount"
    assert ed.protected_label("m_xp.m_currentDriverLevel[EHV].nValue") == "m_currentDriverLevel"


def test_edit_fame_and_currency_keeps_wallet_identity(tmp_path):
    src, dst = tmp_path / "in.dat", tmp_path / "out.dat"
    src.write_bytes(build_character())
    out = ed.edit_file(KEY, str(src), str(dst), {"fame": 100_000, "gold": 5000, "rdollars": 10**9})
    assert out["fame"] == 100_000
    for c in ("gold", "rdollars"):
        w = out[c]
        assert w["Balance"] == w["TotalEarned"] + w["TotalGifted"] - w["TotalSpent"]
    assert out["gold"]["Balance"] == 5000 and out["mdollars"]["Balance"] == 5          # untouched
    again = ed.SaveFile(dst.read_bytes(), KEY)
    assert again.get("m_bQuestsUnlocked") is True and again.get("m_name") == (b"RETR0", 0)


def test_fame_above_32_bits_uses_high_value():
    s = ed.SaveFile(build_character(), KEY)
    ed.set_fame(s, (3 << 32) + 7)
    t = ed.SaveFile(s.to_bytes(), KEY)
    assert ed.summary(t)["fame"] == (3 << 32) + 7


def test_refuses_unsafe_edits(tmp_path):
    src = tmp_path / "in.dat"; src.write_bytes(build_character())
    with pytest.raises(ValueError):
        ed.edit_file(KEY, str(src), str(src), {"fame": 1})                  # in-place write
    (tmp_path / "exists.dat").write_bytes(b"x")
    with pytest.raises(FileExistsError):
        ed.edit_file(KEY, str(src), str(tmp_path / "exists.dat"), {"fame": 1})
    with pytest.raises(ValueError):
        ed.edit_file(KEY, str(src), str(tmp_path / "o1.dat"), {"gold": 0})   # below earned (3)
    with pytest.raises(KeyError):
        ed.edit_file(KEY, str(src), str(tmp_path / "o2.dat"), {"wrenches": 1})
    assert not (tmp_path / "o1.dat").exists() and not (tmp_path / "o2.dat").exists()


def test_rejects_corrupt_files():
    data = bytearray(build_character())
    data[40] ^= 0xFF
    with pytest.raises(ValueError):
        ed.SaveFile(bytes(data), KEY)
    with pytest.raises(ValueError):
        ed.SaveFile(build_character(), bytes(64))                           # wrong key


def test_read_key_from_minimal_elf(tmp_path):
    seg_off, key = 0x1000, os.urandom(64)
    blob = bytearray(seg_off + 0x100)
    blob[:4] = b"\x7fELF"; blob[4] = 2
    struct.pack_into("<Q", blob, 0x20, 0x40)
    struct.pack_into("<HH", blob, 0x36, 56, 1)
    struct.pack_into("<IIQQQQ", blob, 0x40, 1, 5, seg_off, ed.KEY_VADDR - 0x10, 0, 0x100)
    blob[seg_off + 0x10:seg_off + 0x50] = key
    p = tmp_path / "lib.so"; p.write_bytes(bytes(blob))
    assert ed.read_key(str(p)) == key


# ---- containers, generic fields, and the workspace tool (synthetic data only) ----
import io  # noqa: E402
import json  # noqa: E402
import tarfile  # noqa: E402
import zlib  # noqa: E402

sys.path.insert(0, str(ROOT / "server" / "tools" / "save_editor"))
import retr0_save_tool as tool  # noqa: E402


def _bundle(files):
    out = struct.pack("<II", 2, len(files))
    for name, data in files.items():
        out += struct.pack("<I", len(name)) + name.encode() + struct.pack("<I", len(data)) + data
    return out


def test_bundle_and_cloud_blob_round_trip():
    files = {"character.2.dat": build_character(), "nrc.bin.2.dat": b"x" * 5}
    raw = _bundle(files)
    assert ed.split_bundle(raw) == files
    blob = struct.pack("<III", 0, 1, len(raw)) + zlib.compress(raw, 9)
    assert ed.unbox_cloud_save(blob) == raw
    with pytest.raises(ValueError):
        ed.split_bundle(_bundle({"../evil.2.dat": b"x"}))


def test_generic_fields_decode_and_edit():
    s = ed.SaveFile(build_character(fame=500, level=2), KEY)
    rows = {r["name"]: r for r in s.fields()}
    assert rows["m_xp.m_currentDriverLevel[EHV].nValue"]["value"] == 2
    assert rows["m_xp.m_currentDriverLevel[EHV].nValue"]["protected"]
    assert rows["m_name"]["editable"] is False
    s.set_field(rows["m_xp.m_currentDriverLevel[EHV].nValue"]["addr"], 7)
    s.set_field(rows["m_bQuestsUnlocked"]["addr"], "false")
    s.set_field(rows["m_xp.m_totalEarned"]["addr"], 123456)
    t = ed.SaveFile(s.to_bytes(), KEY)
    r2 = {r["name"]: r for r in t.fields()}
    assert r2["m_xp.m_currentDriverLevel[EHV].nValue"]["value"] == 7
    assert r2["m_bQuestsUnlocked"]["value"] is False and r2["m_xp.m_totalEarned"]["value"] == 123456
    with pytest.raises(ValueError):
        s.set_field(rows["m_name"]["addr"], "x")


def test_prefixless_label_fallback():
    s = ed.SaveFile(build_character(), KEY)
    assert "CreditGain" in s._labels_for(0, "IDX:[id].m_nCreditGain[EHV].nValue[0]")


def _keyfile(tmp_path):
    """A minimal ELF holding the synthetic KEY at the save-key address, so the tool reads it like the real library."""
    seg_off = 0x1000
    blob = bytearray(seg_off + 0x100)
    blob[:4] = b"\x7fELF"; blob[4] = 2
    struct.pack_into("<Q", blob, 0x20, 0x40)
    struct.pack_into("<HH", blob, 0x36, 56, 1)
    struct.pack_into("<IIQQQQ", blob, 0x40, 1, 5, seg_off, ed.KEY_VADDR, 0, 0x100)
    blob[seg_off:seg_off + 64] = KEY
    p = tmp_path / "lib.so"; p.write_bytes(bytes(blob))
    return str(p)


def test_workspace_imports_every_container_and_edits(tmp_path):
    w = tool.Workspace(tmp_path / "server", _keyfile(tmp_path))
    char = build_character()
    sources = tmp_path / "src"; (sources / "doc").mkdir(parents=True)
    (sources / "doc" / "character.2.dat").write_bytes(char)
    (sources / "single.2.dat").write_bytes(char)
    (sources / "TempSaveGame.dat").write_bytes(_bundle({"character.2.dat": char}))
    raw = _bundle({"character.2.dat": char})
    (sources / "cloud").write_bytes(struct.pack("<III", 0, 1, len(raw)) + zlib.compress(raw))
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        info = tarfile.TarInfo("doc/character.2.dat"); info.size = len(char); t.addfile(info, io.BytesIO(char))
    (sources / "backup.tar").write_bytes(buf.getvalue())
    for src in ("doc", "TempSaveGame.dat", "cloud", "backup.tar"):
        out = w.import_(str(sources / src))
        assert out["loaded"] and out["files"] == ["character.2.dat"], src
    with pytest.raises(tool.ToolError):
        w.import_(str(sources / "nothing_here"))
    out = w.set({"fame": 2000, "gold": 900})
    assert out["summary"]["fame"] == 2000 and out["summary"]["gold"]["Balance"] == 900
    gold = w.fields("m_Gold.m_Balance", 5)["fields"][0]
    out = w.set_field(gold["addr"], "1000")                     # routed through the wallet setter
    g = out["summary"]["gold"]
    assert g["Balance"] == 1000 and g["Balance"] == g["TotalEarned"] + g["TotalGifted"] - g["TotalSpent"]
    assert len(out["changes"]) == 2
    exp = w.export(str(tmp_path / "export"))
    assert exp["files"] == ["character.2.dat"]
    with pytest.raises(tool.ToolError):
        w.export(str(tmp_path / "export"))                       # never overwrites an export
    assert w.revert()["summary"]["fame"] == 3060


def test_tool_cli_reports_errors_as_json(tmp_path, capsys):
    rc = tool.main(["--root", str(tmp_path), "--key-source", _keyfile(tmp_path), "status"])
    assert rc == 0 and json.loads(capsys.readouterr().out) == {"ok": True, "loaded": False}
    rc = tool.main(["--root", str(tmp_path), "--key-source", _keyfile(tmp_path), "set", "fame=1"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["ok"] is False and "no save loaded" in out["error"]


def test_set_level_writes_level_xp_progress_and_lifetime_fame():
    """SV-30: the displayed Player Level is m_currentDriverLevel; m_amount must lie inside that level's band."""
    s = ed.SaveFile(build_character(fame=3060, level=0), KEY)
    ed.apply_edits(s, {"level": 3, "xp": 4560})                 # one race short of level 4 (4,620)
    t = ed.SaveFile(s.to_bytes(), KEY)
    sm = ed.summary(t)
    assert (sm["driver_level"], sm["driver_xp"], sm["next_level_xp"]) == (3, 4560, 4620)
    assert sm["fame"] == 4560                                    # lifetime fame raised to at least the XP
    prog = struct.unpack("<f", t._entry("m_xp.m_currentDriverLevelProgress").value)[0]
    assert abs(prog - (4560 - 3120) / (4620 - 3120)) < 1e-6
    ed.apply_edits(t, {"level": 2})                              # XP defaults to the start of the level
    assert ed.summary(t)["driver_xp"] == 1920 and ed.summary(t)["fame"] == 4560   # fame never lowered
    for bad in ({"level": 3, "xp": 4620}, {"level": 3, "xp": 100}, {"level": -1}, {"level": ed.MAX_LEVEL + 1}):
        with pytest.raises(ValueError):
            ed.apply_edits(ed.SaveFile(build_character(), KEY), bad)


def test_level_table_matches_known_points():
    assert ed.level_start(0) == 0 and ed.level_start(1) == 920 and ed.level_start(4) == 4620
    assert ed.level_start(16) <= 64220 < ed.level_start(17)      # a real level-16 save
    assert list(ed.LEVEL_XP) == sorted(set(ed.LEVEL_XP))
