"""Tests for the Weekly Time Trial tools, on a SYNTHETIC events.dat (invented series, cars and tracks; no EA data)."""
import hashlib
import json
import struct
import sys
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "services" / "local_service"))
import wtt_events as w  # noqa: E402
import wtt_publish as pub  # noqa: E402

KEY = bytes(range(11, 19))
CARS = {101: "Test Car A", 202: "Test Car B", 303: "Test Car C"}


def lp(s):
    b = s.encode() if isinstance(s, str) else s
    return struct.pack("<I", len(b)) + b


def tier(name, stream, cars, track):
    out = lp(name) + lp("GAMETEXT_" + name) + struct.pack("<5i", 9, 700, stream, 1, 11) + b"\x00"
    out += struct.pack("<I", len(cars)) + b"".join(struct.pack("<I", c) + b"\x03" for c in cars)
    out += lp("Sponsor") + lp("sponsor;other") + lp("") + struct.pack("<I", 1)
    out += struct.pack("<ii", 3, 8000 + stream) + lp(track) + b"\x00" * 16
    return out


def entry(series, sub, start, end, wtt, group=""):
    out = struct.pack("<IIii", series, sub, start, end) + b"\x00" + struct.pack("<i", 0)
    out += lp(group) + lp("") + lp("") + struct.pack("<i", -1) + bytes([1 if wtt else 0, 0, 0])
    out += b"".join(lp("") for _ in range(6))
    return out


def build_events():
    streams = b"".join(struct.pack("<I", sid) + lp(f"LTS_{sid}_TEST_SERIES_TITLE") + struct.pack("<I", 7) + lp("x")
                       for sid in (10, 11, 12))
    tiers = tier("T10A", 10, [101], "Track One") + tier("T10B", 10, [101], "Track Two") + tier("T11A", 11, [202], "Track Three")
    entries = [entry(5, 0, 1_500_000_000, 1_500_600_000, False, "limited_time_series"),
               entry(10, 2, 1_700_000_000, 1_700_604_800, True),
               entry(11, 2, 1_700_604_800, 1_701_209_600, True),
               entry(12, 2, 1_701_209_600, 1_701_814_400, True)]
    return b"RRCE" + struct.pack("<I", 0x82) + streams + tiers + struct.pack("<I", len(entries)) + b"".join(entries) + b"END!"


def test_cipher_round_trip_and_key_from_elf(tmp_path):
    plain = build_events()
    enc = w.rc4_drop(KEY, plain)
    assert enc != plain and w.rc4_drop(KEY, enc) == plain
    seg = 0x1000
    blob = bytearray(seg + 0x100)
    blob[:4] = b"\x7fELF"; blob[4] = 2
    struct.pack_into("<Q", blob, 0x20, 0x40)
    struct.pack_into("<HH", blob, 0x36, 56, 1)
    struct.pack_into("<IIQQQQ", blob, 0x40, 1, 5, seg, w.NCT_KEY_VADDR - 0x10, 0, 0x100)
    blob[seg + 0x10:seg + 0x18] = KEY
    p = tmp_path / "lib.so"; p.write_bytes(bytes(blob))
    assert w.read_elf_bytes(str(p), w.NCT_KEY_VADDR, 8) == KEY


def test_parse_finds_schedule_and_weekly_time_trials():
    ev = w.Events(build_events())
    assert len(ev.entries) == 4 and [e["series"] for e in ev.entries if e["wtt"]] == [10, 11, 12]
    cat = {c["series"]: c for c in ev.catalogue(CARS)}
    assert cat[10]["title"] == "LTS_10_TEST_SERIES_TITLE" and cat[10]["tiers"] == 2
    assert [c["name"] for c in cat[10]["cars"]] == ["Test Car A"] and cat[10]["tracks"] == ["Track One", "Track Two"]
    assert cat[12]["tiers"] == 0
    with pytest.raises(ValueError):
        w.Events(b"XXXX" + build_events()[4:])


def test_schedule_moves_only_the_listed_series_and_overrides_cars():
    ev = w.Events(build_events())
    before = ev.plain()
    done = ev.apply_schedule([{"series": 10, "start": 1_800_000_000, "days": 7, "car": 303},
                              {"series": 11, "start": 1_800_604_800}], CARS)
    assert done[0]["car_slots_changed"] == 2 and done[1]["car_slots_changed"] == 0
    after = w.Events(ev.plain())
    e = {x["series"]: x for x in after.entries}
    assert (e[10]["start"], e[10]["end"]) == (1_800_000_000, 1_800_604_800)
    assert (e[12]["start"], e[12]["end"]) == (1_701_209_600, 1_701_814_400)        # untouched
    assert len(ev.plain()) == len(before)                                         # fixed-size edits only
    assert {c for t in after.tiers(10, set(CARS)) for _, c in t["cars"]} == {303}
    diff = sum(1 for a, b in zip(before, ev.plain()) if a != b)
    assert 0 < diff <= 8 * 2 + 4 * 2                                              # two windows + two car ids


def test_schedule_refuses_bad_input():
    ev = w.Events(build_events())
    with pytest.raises(ValueError):
        ev.apply_schedule([{"series": 5, "start": 1_800_000_000}], CARS)           # not a weekly time trial
    with pytest.raises(ValueError):
        ev.apply_schedule([{"series": 10, "start": 1_800_000_000}, {"series": 11, "start": 1_800_100_000}], CARS)
    with pytest.raises(ValueError):
        ev.apply_schedule([{"series": 10, "start": 1_800_000_000, "car": 999}], CARS)
    assert w.rotation([12, 11, 10], 100, 3)[2] == {"series": 10, "start": 100 + 2 * 7 * 86400, "days": 7}
    with pytest.raises(ValueError):
        w.rotation([1], 0, 2)


def test_update_pack_layout():
    big = bytes(range(256)) * 400                    # compressible -> stored as FMASZ1 + zlib
    rnd = b"".join(hashlib.sha256(i.to_bytes(4, "little")).digest() for i in range(3000))   # incompressible -> raw
    text, pack, info = w.build_update({"/data/a.dat": big, "/data/b.nct": rnd}, "20261126000000")
    lines = [l.split("\t") for l in text.decode().strip().split("\n")]
    assert [l[0] for l in lines] == ["/asset_list_updates.info", "/data/a.dat", "/data/b.nct"]
    p = 0
    for path, md5, stored, size in lines:
        key, n = struct.unpack_from("<II", pack, p)
        body = pack[p + 8:p + 8 + n]; p += 8 + n
        assert key == w.djb2_key(path) and n == int(stored) and hashlib.md5(body).hexdigest() == md5
        raw = zlib.decompress(body[6:]) if body.startswith(b"FMASZ1") else body
        assert len(raw) == int(size)
    assert p == len(pack) and lines[1][2] != lines[1][3] and lines[2][2] == lines[2][3]
    assert w.djb2_key("") == 5381


def test_publisher_end_to_end(tmp_path):
    root = tmp_path / "server"
    (root / "runtime" / "sync_data").mkdir(parents=True)
    (root / "runtime" / "sync_data" / "cars.json").write_text(json.dumps({"cars": [{"id": k, "name": v} for k, v in CARS.items()]}))
    src = tmp_path / "game" / "files" / ".depot" / "data"; src.mkdir(parents=True)
    (src / "events.dat.nct").write_bytes(w.rc4_drop(KEY, build_events()))
    keyfile = tmp_path / "lib.so"
    seg = 0x1000; blob = bytearray(seg + 0x100); blob[:4] = b"\x7fELF"; blob[4] = 2
    struct.pack_into("<Q", blob, 0x20, 0x40); struct.pack_into("<HH", blob, 0x36, 56, 1)
    struct.pack_into("<IIQQQQ", blob, 0x40, 1, 5, seg, w.NCT_KEY_VADDR, 0, 0x100); blob[seg:seg + 8] = KEY
    keyfile.write_bytes(bytes(blob))
    p = pub.Publisher(root, str(keyfile))
    assert p.import_base(folder=str(tmp_path / "game"))["weekly_time_trials"] == 3
    with pytest.raises(ValueError):
        p.rotate(2, start=1_900_000_000)              # auto-fill only uses series with 3+ stages and a known car
    out = p.set_schedule([{"series": 10, "start": 1_900_000_000, "days": 7, "car": 202},
                          {"series": 11, "start": 1_900_604_800, "days": 7}])
    assert [x["series"] for x in out["weeks"]] == [10, 11] and out["weeks"][0]["car"] == 202
    res = p.publish()
    a = json.loads((root / "runtime" / "sync_data" / "asset_updates" / "announce.json").read_text())
    assert a["name"] == "asset_list_updates.txt" and a["md5"] == res["list_md5"]
    served = (root / "cdn" / "rr3" / "live" / "asset_list_updates" / f"{a['md5']}.txt").read_bytes()
    key, n = struct.unpack_from("<II", served)
    assert key == w.djb2_key("asset_list_updates.txt") and hashlib.md5(served[8:8 + n]).hexdigest() == a["md5"]
    assert (root / "cdn" / "rr3" / "live" / "asset_list_updates" / f"{a['md5']}.bin").exists()
    assert p.unpublish() == {"published": False} and not (root / "runtime" / "sync_data" / "asset_updates" / "announce.json").exists()


# ---- shuffle and automatic top-up ----
def build_many(n=8):
    sids = list(range(20, 20 + n))
    streams = b"".join(struct.pack("<I", s) + lp(f"LTS_{s}_T") + struct.pack("<I", 7) + lp("x") for s in sids)
    tiers = b"".join(tier(f"T{s}{k}", s, [101 + 101 * (s % 3)], f"Track {s}-{k}") for s in sids for k in range(3))
    entries = [entry(5, 0, 1_500_000_000, 1_500_600_000, False, "limited_time_series")]
    entries += [entry(s, 2, 1_700_000_000 + i * 604800, 1_700_604_800 + i * 604800, True) for i, s in enumerate(sids)]
    return b"RRCE" + struct.pack("<I", 0x82) + streams + tiers + struct.pack("<I", len(entries)) + b"".join(entries)


def _publisher(tmp_path, n=8):
    root = tmp_path / "server"
    (root / "runtime" / "sync_data").mkdir(parents=True)
    (root / "runtime" / "sync_data" / "cars.json").write_text(json.dumps({"cars": [{"id": k, "name": v} for k, v in CARS.items()]}))
    src = tmp_path / "game"; src.mkdir()
    (src / "events.dat.nct").write_bytes(w.rc4_drop(KEY, build_many(n)))
    seg = 0x1000; blob = bytearray(seg + 0x100); blob[:4] = b"\x7fELF"; blob[4] = 2
    struct.pack_into("<Q", blob, 0x20, 0x40); struct.pack_into("<HH", blob, 0x36, 56, 1)
    struct.pack_into("<IIQQQQ", blob, 0x40, 1, 5, seg, w.NCT_KEY_VADDR, 0, 0x100); blob[seg:seg + 8] = KEY
    (tmp_path / "lib.so").write_bytes(bytes(blob))
    p = pub.Publisher(root, str(tmp_path / "lib.so"))
    p.import_base(folder=str(src))
    return p


def test_shuffle_is_random_distinct_and_reproducible(tmp_path):
    p = _publisher(tmp_path)
    a = [x["series"] for x in p.rotate(5, start=1_900_000_000, shuffle=True, seed=7)["weeks"]]
    assert len(set(a)) == 5 and set(a) <= set(range(20, 28))
    (p.dir / "history.json").unlink()
    b = [x["series"] for x in p.rotate(5, start=1_900_000_000, shuffle=True, seed=7)["weeks"]]
    assert a == b                                                       # same seed, same order
    c = [x["series"] for x in p.rotate(3, start=1_900_000_000, shuffle=True, seed=1)["weeks"]]
    assert not set(c) & set(b)                                          # unused series first (8 = 5 + 3)
    d = p.rotate(4, start=1_900_000_000, shuffle=True, seed=2)["weeks"]   # all used: history starts over
    assert len(d) == 4


def test_auto_top_up(tmp_path):
    import datetime as dt
    p = _publisher(tmp_path)
    assert p.auto() == {"auto": "off"}                                  # off by default
    assert p.auto_config(enabled=1, min_weeks=2, batch=3)["enabled"] is True
    now = dt.datetime(2030, 1, 2, 12, tzinfo=dt.UTC)                    # a Wednesday
    r = p.auto(now)
    assert r["auto"] == "topped up" and r["added"] == 3 and r["first_new_week"] == p.this_tuesday(now)
    weeks = json.loads(p.sched.read_text())
    assert len(weeks) == 3 and json.loads(p.announce.read_text())["md5"] == r["list_md5"]
    assert p.auto(now) == {"auto": "enough weeks", "upcoming": 3}
    later = now + dt.timedelta(days=15)                                 # only 1 upcoming week left
    r2 = p.auto(later)
    weeks2 = json.loads(p.sched.read_text())
    assert r2["added"] == 3 and weeks2[:3] == weeks                     # published weeks unchanged
    assert weeks2[3]["start"] == weeks[2]["start"] + 7 * 86400          # continues right after the last week
    assert len({x["series"] for x in weeks2}) == len(weeks2)
