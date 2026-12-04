"""Project RETR0 - publish Weekly Time Trials from the server (JSON output for the control panel).

Commands (all under the server package root, --root):
  import-base --from-device [--serial S] | --from-folder <game files or data folder>
      keep the user's own data/events.dat.nct as runtime/wtt/base/events.dat.nct (never edited)
  catalogue                      the 384 weekly time trials: series, title, cars, tracks (cached)
  schedule                       the current schedule (runtime/wtt/schedule.json)
  set-schedule <json file>       [{"series": 1595, "start": unix, "days": 7, "car": optional id}, ...]
  rotate --weeks N [--start unix] [--days 7]
                                 N back-to-back weeks from this week's Tuesday 00:00 UTC, newest series first
  publish                        build events.dat from the base + schedule and announce it to games
  unpublish                      stop announcing (games keep what they already downloaded)
  status
Delivery: the sync service answers AssetManager sub-sync 10449/2448 with the announced list (NW-104); the list and
its files are served by the CDN service from cdn/rr3/live/asset_list_updates/.
"""
import argparse
import datetime
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wtt_events as w  # noqa: E402

PKG = "com.ea.games.r3_row"
DEVICE_EVENTS = f"/sdcard/Android/data/{PKG}/files/.depot/data/events.dat.nct"
LIST_NAME = "asset_list_updates"


class Fail(Exception):
    pass


class Publisher:
    def __init__(self, root: Path, key_source: str = None):
        self.root = root
        self.dir = root / "runtime" / "wtt"
        self.base = self.dir / "base" / "events.dat.nct"
        self.sched = self.dir / "schedule.json"
        self.cat = self.dir / "catalogue.json"
        self.cdn = root / "cdn" / "rr3" / "live" / LIST_NAME
        self.announce = root / "runtime" / "sync_data" / "asset_updates" / "announce.json"
        self.key_source = key_source
        self._key = None

    @property
    def key(self):
        if self._key is None:
            for c in ([self.key_source] if self.key_source else
                      [str(self.root / "client" / "apk" / "rr3_14.0.1_original.apk")]):
                if c and os.path.isfile(c):
                    self._key = w.read_elf_bytes(c, w.NCT_KEY_VADDR, w.NCT_KEY_LEN)
                    return self._key
            raise Fail("RR3 APK not found to read the data key (client\\apk\\rr3_14.0.1_original.apk)")
        return self._key

    def cars(self):
        p = self.root / "runtime" / "sync_data" / "cars.json"
        if not p.exists():
            raise Fail("build the car list first (Gifts > Choose cars > Rebuild list)")
        return {int(c["id"]): c["name"] for c in json.loads(p.read_text(encoding="utf-8"))["cars"]}

    def events(self):
        if not self.base.exists():
            raise Fail("no base events.dat yet: run import-base")
        return w.Events(w.rc4_drop(self.key, self.base.read_bytes()))

    # ---- commands
    def import_base(self, from_device=False, folder=None, serial=None):
        if from_device:
            cmd = ["adb"] + (["-s", serial] if serial else []) + ["exec-out", f"cat {DEVICE_EVENTS}"]
            raw = subprocess.run(cmd, capture_output=True, timeout=120).stdout
            source = "device"
        else:
            f = Path(folder)
            cands = [f, f / "events.dat.nct", f / "data" / "events.dat.nct", f / ".depot" / "data" / "events.dat.nct",
                     f / "files" / ".depot" / "data" / "events.dat.nct"]
            p = next((c for c in cands if c.is_file()), None)
            if p is None:
                raise Fail(f"events.dat.nct not found in {folder}")
            raw, source = p.read_bytes(), str(p)
        ev = w.Events(w.rc4_drop(self.key, raw))                 # refuses anything that does not parse
        if sum(e["wtt"] for e in ev.entries) == 0:
            raise Fail("this events.dat has no weekly time trials")
        self.base.parent.mkdir(parents=True, exist_ok=True)
        if self.base.exists() and self.base.read_bytes() != raw:
            self.base.rename(self.base.with_suffix(".nct." + datetime.datetime.now().strftime("%Y%m%d_%H%M%S")))
        self.base.write_bytes(raw)
        if self.cat.exists():
            self.cat.unlink()
        return {"base": str(self.base), "source": source, "bytes": len(raw), "md5": hashlib.md5(raw).hexdigest(),
                "entries": len(ev.entries), "weekly_time_trials": sum(e["wtt"] for e in ev.entries)}

    def catalogue(self):
        if self.cat.exists() and self.cat.stat().st_mtime >= self.base.stat().st_mtime:
            return json.loads(self.cat.read_text(encoding="utf-8"))
        out = {"series": self.events().catalogue(self.cars())}
        self.cat.write_text(json.dumps(out), encoding="utf-8")
        return out

    def schedule(self):
        weeks = json.loads(self.sched.read_text(encoding="utf-8")) if self.sched.exists() else []
        cat = {c["series"]: c for c in self.catalogue()["series"]} if self.base.exists() else {}
        now = int(datetime.datetime.now(datetime.UTC).timestamp())
        rows = []
        for x in sorted(weeks, key=lambda x: x["start"]):
            c = cat.get(x["series"], {})
            end = x["start"] + x.get("days", 7) * 86400
            rows.append({**x, "end": end, "title": c.get("title", ""), "tracks": c.get("tracks", [])[:6],
                         "cars": [k["name"] for k in c.get("cars", [])],
                         "state": "running" if x["start"] <= now < end else ("past" if end <= now else "upcoming")})
        return {"weeks": rows, "now": now}

    def set_schedule(self, weeks):
        cars = self.cars()
        ev = self.events()
        ev.apply_schedule(weeks, cars)                       # validates (series, overlaps, car ids)
        self.sched.parent.mkdir(parents=True, exist_ok=True)
        self.sched.write_text(json.dumps(weeks, indent=1), encoding="utf-8")
        return self.schedule()

    # ---- choosing series
    def _eligible(self, newest_first=True):
        """Series that make a good week: a known car and at least 3 stages."""
        cat = self.catalogue()["series"]
        if newest_first:
            cat = sorted(cat, key=lambda c: -c["original_start"])
        return [c["series"] for c in cat if c["tiers"] >= 3 and c["cars"]]

    @staticmethod
    def this_tuesday(now=None):
        today = (now or datetime.datetime.now(datetime.UTC)).replace(hour=0, minute=0, second=0, microsecond=0)
        return int((today - datetime.timedelta(days=(today.weekday() - 1) % 7)).timestamp())

    def _history(self):
        p = self.dir / "history.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []

    def _random_series(self, n, exclude, seed=None):
        """n distinct random series, not in `exclude`, preferring ones not used before (history.json). When fewer
        than n unused ones are left, the history starts over (every series has had its turn)."""
        import random
        rng = random.Random(seed)
        pool = [s for s in self._eligible(False) if s not in exclude]
        used = set(self._history())
        fresh = [s for s in pool if s not in used]
        if len(fresh) < n:
            fresh = pool
            (self.dir / "history.json").write_text("[]", encoding="utf-8")
        if len(fresh) < n:
            raise Fail(f"only {len(fresh)} series available for {n} weeks")
        return rng.sample(fresh, n)

    def _remember(self, series):
        self.dir.mkdir(parents=True, exist_ok=True)
        h = self._history() + [s for s in series if s not in self._history()]
        (self.dir / "history.json").write_text(json.dumps(h), encoding="utf-8")

    def rotate(self, weeks, start=None, days=7, shuffle=False, seed=None):
        if start is None:
            start = self.this_tuesday()
        series = self._random_series(weeks, set(), seed) if shuffle else self._eligible()
        out = self.set_schedule(w.rotation(series, start, weeks, days))
        if shuffle:
            self._remember(series)
        return out

    # ---- automatic top-up
    def auto_config(self, enabled=None, min_weeks=None, batch=None):
        p = self.dir / "auto.json"
        cfg = {"enabled": False, "min_weeks": 4, "batch": 12, "keep_past_weeks": 4}
        if p.exists():
            cfg.update(json.loads(p.read_text(encoding="utf-8")))
        changed = False
        for k, v in (("enabled", enabled), ("min_weeks", min_weeks), ("batch", batch)):
            if v is not None:
                cfg[k] = bool(v) if k == "enabled" else max(1, min(100, int(v))); changed = True
        if changed:
            self.dir.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(cfg), encoding="utf-8")
        return cfg

    def auto(self, now=None):
        """If enabled and fewer than min_weeks upcoming (or running) weeks remain: drop old past weeks, add a random
        batch of weeks after the last one, and publish. Weeks already published never change."""
        cfg = self.auto_config()
        if not cfg["enabled"]:
            return {"auto": "off"}
        if not self.base.exists():
            return {"auto": "no base events.dat"}
        now_dt = now or datetime.datetime.now(datetime.UTC)
        now_s = int(now_dt.timestamp())
        weeks = json.loads(self.sched.read_text(encoding="utf-8")) if self.sched.exists() else []
        end = lambda x: x["start"] + x.get("days", 7) * 86400
        upcoming = [x for x in weeks if end(x) > now_s]
        if len(upcoming) >= cfg["min_weeks"]:
            return {"auto": "enough weeks", "upcoming": len(upcoming)}
        past = sorted((x for x in weeks if end(x) <= now_s), key=lambda x: x["start"])[-cfg["keep_past_weeks"]:]
        kept = past + upcoming
        start = max([end(x) for x in kept] + [self.this_tuesday(now_dt)])
        series = self._random_series(cfg["batch"], {x["series"] for x in kept})
        added = w.rotation(series, start, cfg["batch"])
        self.set_schedule(kept + added)
        self._remember(series)
        res = self.publish()
        return {"auto": "topped up", "added": len(added), "first_new_week": start, "list_md5": res["list_md5"]}

    def publish(self):
        weeks = json.loads(self.sched.read_text(encoding="utf-8")) if self.sched.exists() else []
        if not weeks:
            raise Fail("the schedule is empty: set one first")
        ev = self.events()
        done = ev.apply_schedule(weeks, self.cars())
        nct = w.rc4_drop(self.key, ev.plain())
        version = datetime.datetime.now(datetime.UTC).strftime("%Y%m%d%H%M%S")
        list_text, pack, _ = w.build_update({"/data/events.dat.nct": nct}, version)
        md5 = hashlib.md5(list_text).hexdigest()
        self.cdn.mkdir(parents=True, exist_ok=True)
        (self.cdn / f"{md5}.bin").write_bytes(pack)
        # The game fetches the list itself from <md5>.txt like any CDN file: u32 key (djb2 of the asset name),
        # u32 length, then the bytes (AD-05/06); a bare text file fails with "Didn't match its hash" (run 43).
        name = LIST_NAME + ".txt"
        (self.cdn / f"{md5}.txt").write_bytes(
            w.struct.pack("<II", w.djb2_key(name), len(list_text)) + list_text)
        out = self.dir / "out"; out.mkdir(parents=True, exist_ok=True)
        (out / "asset_list_updates.txt").write_bytes(list_text)
        (out / "events.dat.nct").write_bytes(nct)
        self.announce.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.announce.with_suffix(".tmp")
        tmp.write_text(json.dumps({"name": LIST_NAME + ".txt", "md5": md5, "version": version,
                                   "weeks": len(weeks)}), encoding="utf-8")
        os.replace(tmp, self.announce)
        return {"published": True, "list_md5": md5, "version": version, "pack": str(self.cdn / f"{md5}.bin"),
                "events_md5": hashlib.md5(nct).hexdigest(), "weeks": done}

    def unpublish(self):
        if self.announce.exists():
            self.announce.unlink()
        return {"published": False}

    def status(self):
        a = json.loads(self.announce.read_text(encoding="utf-8")) if self.announce.exists() else None
        return {"base": self.base.exists(), "published": a, "auto_config": self.auto_config(),
                **(self.schedule() if self.base.exists() else {"weeks": []})}


def main(argv=None):
    ap = argparse.ArgumentParser(description="RETR0 Weekly Time Trials (JSON output)")
    ap.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
    ap.add_argument("--key-source")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("import-base"); g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--from-device", action="store_true"); g.add_argument("--from-folder"); s.add_argument("--serial")
    sub.add_parser("catalogue"); sub.add_parser("schedule"); sub.add_parser("publish"); sub.add_parser("unpublish")
    sub.add_parser("status")
    s = sub.add_parser("set-schedule"); s.add_argument("file")
    s = sub.add_parser("rotate"); s.add_argument("--weeks", type=int, default=12); s.add_argument("--start", type=int)
    s.add_argument("--days", type=int, default=7); s.add_argument("--shuffle", action="store_true")
    s.add_argument("--seed", type=int)
    s = sub.add_parser("auto-config"); s.add_argument("--enabled", type=int); s.add_argument("--min-weeks", type=int)
    s.add_argument("--batch", type=int)
    sub.add_parser("auto")
    a = ap.parse_args(argv)
    p = Publisher(Path(a.root), a.key_source)
    try:
        if a.cmd == "import-base":
            out = p.import_base(a.from_device, a.from_folder, a.serial)
        elif a.cmd == "catalogue":
            out = p.catalogue()
        elif a.cmd == "schedule":
            out = p.schedule()
        elif a.cmd == "set-schedule":
            out = p.set_schedule(json.loads(Path(a.file).read_text(encoding="utf-8")))
        elif a.cmd == "rotate":
            out = p.rotate(a.weeks, a.start, a.days, a.shuffle, a.seed)
        elif a.cmd == "auto-config":
            out = p.auto_config(a.enabled, a.min_weeks, a.batch)
        elif a.cmd == "auto":
            out = p.auto()
        elif a.cmd == "publish":
            out = p.publish()
        elif a.cmd == "unpublish":
            out = p.unpublish()
        else:
            out = p.status()
        print(json.dumps({"ok": True, **out}))
        return 0
    except (Fail, ValueError, OSError, KeyError, subprocess.TimeoutExpired) as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
