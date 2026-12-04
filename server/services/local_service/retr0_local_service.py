"""Project RETR0 - independently operated local CloudCell-compatible service (clean-room, test use).

What it is: a small HTTP server that speaks the request/response format documented in
07_DOCUMENTATION/NETWORKING_ANALYSIS.md (section 8) using the clean-room codec. It has its own endpoints,
its own member ids and its own random tokens. It contains no EA code or data, never contacts EA
infrastructure, and accepts no EA credentials.

Scope (first slice):
  * POST .../CC_Sync.php
      - authentication requests  -> success reply with a locally issued member id and token
      - batched sync requests     -> one reply part per queued sub-sync, in order
  * PUT/GET /retr0/cloudsave/<member>/<key>  - local blob store for the cloud-save upload URL it hands out

Sub-sync handling: a few sub-syncs get real replies (server variables, cloud-save upload URL and validate,
PvP server list). Every other sub-sync gets an EMPTY part. The client already supports empty parts: a
failed sync (u32 ok = 0) completes every queued sub-sync with one. Whether each feature behaves well with
an empty part is UNVERIFIED until the runtime test.

Safety: binds 127.0.0.1 by default (the client's network config only allows cleartext to 127.0.0.1).
Identity strings from the client are never logged or stored; devices are keyed by a salted SHA-256.

Usage:
    .venv\\Scripts\\python -I 06_RECONSTRUCTION\\BACKEND\\local_service\\retr0_local_service.py --data-dir <dir>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import secrets
import shutil
import struct
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cloudcell_codec"))
import cloudcell_codec as cc  # noqa: E402

log = logging.getLogger("retr0.local_service")

TOKEN_TIMEOUT_S = 24 * 3600
CLOUDSAVE_PREFIX = "/retr0/cloudsave/"
OFFERWALL_GIFT_KIND = 2   # ad-hoc gift kind the client stores as a claimable offerwall reward (SP-16)
COMMUNITY_GIFT_KIND = 0   # ad-hoc gift kind credited at once as "Community Management" (0xcd7844, SP-17)
OFFERWALL_GIFT_TYPES = ("type:wrench",)   # the offerwall claim credits store reward type 3 (Gold) only (SP-17)
CURRENCY_NAMES = {"type:wrench": "Gold", "type:money": "R$", "type:mdollars": "M$"}
# Operator-defined (custom) gifts: store reward type -> (key it is read with in 0xcee2e0, maximum value, label).
# Limits stay well inside a signed 32-bit int. Car ids are the game's car database ids.
CUSTOM_GIFT_TYPES = {
    "wrench": ("qty", 1_000_000, "Gold"),
    "money": ("qty", 100_000_000, "R$"),
    "mdollars": ("qty", 100_000_000, "M$"),
    "car": ("id", 100_000, "car"),
    # Raise the driver level to N (SP-19): reward 0x1a, applied by 0xb879fc as "add the fame missing for level N";
    # it never lowers a level. Past the level table the game extrapolates linearly; 500 keeps the fame well in int32.
    "driver_level": ("lvl", 500, "driver level"),   # read with "lvl" (0xceeaa4), not qty
}


class Store:
    """Persistent state in one JSON file plus cloud-save blobs. Thread-safe."""

    def __init__(self, data_dir: str | os.PathLike):
        self.dir = Path(data_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / "state.json"
        self.lock = threading.Lock()
        if self.path.exists():
            self.state = json.loads(self.path.read_text(encoding="utf-8"))
        else:
            self.state = {"salt": secrets.token_hex(16), "next_member_id": 1000001,
                          "devices": {}, "tokens": {}, "server_variables": {}}
            self._save()

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.path)

    def device_key(self, ids: tuple, strings: list[bytes]) -> str:
        h = hashlib.sha256(self.state["salt"].encode())
        for i in ids:
            h.update(i.to_bytes(4, "little"))
        for s in strings:
            h.update(len(s).to_bytes(4, "little") + s)
        return h.hexdigest()

    def authenticate(self, device: str) -> tuple[int, str]:
        with self.lock:
            rec = self.state["devices"].get(device)
            if rec is None:
                rec = {"member_id": self.state["next_member_id"]}
                self.state["next_member_id"] += 1
                self.state["devices"][device] = rec
            token = secrets.token_hex(16)
            self.state["tokens"][token] = rec["member_id"]
            self._save()
            return rec["member_id"], token

    def token_member(self, token: str) -> int | None:
        with self.lock:
            return self.state["tokens"].get(token)

    # ---- players: one game install on one device (run 40) ----
    # Every game sends member id 0 and never authenticates, so the server tells players apart by the install's own
    # id strings in the sync header (NW-80 tags 1 and 3, kept by the game in its data folder) plus the device
    # model from the User-Agent (two devices with copied game data share the tags). Only a salted hash is kept.
    def player_key(self, tags: list, model: str) -> str:
        h = hashlib.sha256(self.state["salt"].encode() + b"player")
        for t, v in sorted(tags):
            if t in (1, 3):
                h.update(t.to_bytes(4, "little") + len(v).to_bytes(4, "little") + v)
        h.update(model.encode("utf-8", "replace"))
        return h.hexdigest()[:12]

    def seen_player(self, key: str, model: str, address: str):
        now = int(time.time())
        with self.lock:
            players = self.state.setdefault("players", {})
            p = players.get(key)
            if p is None:
                p = players[key] = {"first_seen": now, "username": ""}
            changed = p.get("model") != model or p.get("address") != address or now - p.get("last_seen", 0) >= 60
            p.update(model=model, address=address, last_seen=now)
            if changed:
                self._save()

    def set_username(self, key: str, name: str):
        with self.lock:
            p = self.state.setdefault("players", {}).setdefault(key, {"first_seen": int(time.time())})
            p["username"] = name
            self._save()

    def players(self) -> dict:
        with self.lock:
            return {k: dict(v) for k, v in self.state.get("players", {}).items()}

    def find_players(self, name: str) -> list[str]:
        """Player keys whose username equals `name` (case-insensitive)."""
        n = name.strip().lower()
        with self.lock:
            return [k for k, v in self.state.get("players", {}).items() if v.get("username", "").lower() == n and n]

    # ---- best times per event (leaderboards) ----
    def record_time(self, event: int, player: str, ms: int, car: int, pr: float) -> bool:
        """Keep the player's best (lowest) time for the event. Returns True when it is a new best."""
        with self.lock:
            ev = self.state.setdefault("times", {}).setdefault(str(event), {})
            old = ev.get(player)
            if old is not None and old["ms"] <= ms:
                return False
            ev[player] = {"ms": int(ms), "car": int(car), "pr": round(float(pr), 2), "at": int(time.time())}
            self._save()
            return True

    def event_times(self, event: int) -> list:
        """[(player, record)] for an event, fastest first."""
        with self.lock:
            ev = dict(self.state.get("times", {}).get(str(event), {}))
        return sorted(ev.items(), key=lambda kv: kv[1]["ms"])

    def server_variables(self) -> dict[str, str]:
        with self.lock:
            return dict(self.state.get("server_variables", {}))

    # ---- published FileManager files (served through sub-sync 13/448) -------------------------------
    @staticmethod
    def _check_file_name(name: str) -> str:
        # Allow-list: every seed file name uses only these characters (e.g. "12", "cc_webbrowser_logo@2x.png").
        if (not name or len(name) > 128 or name in (".", "..")
                or any(not (c.isascii() and (c.isalnum() or c in "._@-")) for c in name)):
            raise ValueError(f"unsafe FileManager file name {name!r}")
        return name

    def publish_file(self, name: str, payload: bytes) -> int:
        """Store a file to push to clients. Returns its new version (bumped on every publish)."""
        self._check_file_name(name)
        d = self.dir / "files"
        d.mkdir(exist_ok=True)
        with self.lock:
            files = self.state.setdefault("files", {})
            ver = int(files.get(name, {}).get("version", 0)) + 1
            (d / name).write_bytes(payload)
            files[name] = {"version": ver}
            self._save()
            return ver

    def published_files(self) -> dict[str, int]:
        with self.lock:
            return {n: int(v["version"]) for n, v in self.state.get("files", {}).items()}

    def file_payload(self, name: str) -> bytes:
        return (self.dir / "files" / self._check_file_name(name)).read_bytes()

    # ---- RETR0 preservation grants, delivered as CloudCell ad-hoc gifts (STORE_PRESERVATION_GRANTS.md) ----
    def queue_gift(self, product_id: int, metadata: str, source: str, kind: int = 2,
                   title: str = "", message: str = "", target: str | None = None) -> int:
        """Queue one gift for delivery through sub-sync 10480. Returns its unique gift id. kind 2 = claimable
        offerwall reward (the client skips ids it already holds); kind 0 = credited at once (no client-side
        duplicate check, so it is offered only once: see take_gifts_to_offer). `target` = a player key: only that
        game is offered the gift; None = the first game that asks."""
        with self.lock:
            g = self.state.setdefault("gifts", {"next_id": 1, "pending": [], "claimed": []})
            gid = g["next_id"]
            g["next_id"] += 1
            rec = {"id": gid, "product_id": product_id, "metadata": metadata, "source": source,
                   "kind": kind, "title": title, "message": message, "queued": int(time.time())}
            if target:
                rec["target"] = target
            g["pending"].append(rec)
            self._save()
            return gid

    def pending_gifts(self) -> list[dict]:
        with self.lock:
            return [dict(x) for x in self.state.get("gifts", {}).get("pending", [])]

    def take_gifts_to_offer(self, player: str | None = None) -> list[dict]:
        """Pending gifts for one 10480 reply, all of ONE kind: the client's listener (0xcd3cfc) reads the kind of
        the first gift only and handles the whole list that way (SP-18), so kinds are never mixed. Kind-0 gifts
        not yet offered go first; otherwise the kind-2 gifts (the client asks twice per session, so both reach it).
        A kind-0 gift is marked "offered" and never offered again (kind 0 has no client-side dedupe)."""
        with self.lock:
            pending = [x for x in self.state.get("gifts", {}).get("pending", [])
                       if x.get("target") in (None, player)]          # untargeted, or meant for this game
            community = [x for x in pending
                         if x.get("kind", OFFERWALL_GIFT_KIND) == COMMUNITY_GIFT_KIND and not x.get("offered")]
            if community:
                now = int(time.time())
                for x in community:
                    x["offered"] = now
                self._save()
                return [dict(x) for x in community]
            return [dict(x) for x in pending if x.get("kind", OFFERWALL_GIFT_KIND) == OFFERWALL_GIFT_KIND]

    def claim_gifts(self, ids: set[int], player: str | None = None) -> list[int]:
        """Mark gifts the client acknowledged (sub-sync 10481) as delivered so they are never sent again.
        A game can only acknowledge gifts it could be offered (untargeted, or targeted at it)."""
        with self.lock:
            g = self.state.get("gifts")
            if not g:
                return []
            done = [x for x in g["pending"] if x["id"] in ids and x.get("target") in (None, player)]
            done_ids = {x["id"] for x in done}
            g["pending"] = [x for x in g["pending"] if x["id"] not in done_ids]
            now = int(time.time())
            for x in done:
                x["claimed"] = now
                if player:
                    x["claimed_by"] = player
            g["claimed"].extend(done)
            self._save()
            return [x["id"] for x in done]

    # ---- cloud save backups (cc::GameSaveManager, NETWORKING_ANALYSIS §8.15). state.json "cloud_saves":
    # {player: [{id, key, at, flag, description, note, size}]}; the bytes live in cloudsave/<player>/<key>.
    # An entry is listed only once its PUT has arrived (size > 0).
    def cloud_upload_slot(self, player: str, flag: int, description: str, note: str) -> dict:
        with self.lock:
            st = self.state
            st["cloud_save_next_id"] = st.get("cloud_save_next_id", 0) + 1
            rec = {"id": st["cloud_save_next_id"], "key": secrets.token_hex(8), "at": 0, "flag": flag,
                   "description": description[:500], "note": note[:500], "size": 0}
            lst = st.setdefault("cloud_saves", {}).setdefault(player, [])
            lst[:] = [r for r in lst if r.get("size")]       # drop slots whose PUT never came
            lst.append(rec)
            self._save()
            return dict(rec)

    def cloud_upload_done(self, player: str, key: str, size: int) -> bool:
        with self.lock:
            for r in self.state.get("cloud_saves", {}).get(player, []):
                if r["key"] == key:
                    r["size"], r["at"] = size, int(time.time())
                    self._save()
                    return True
        return False

    def cloud_saves(self, player: str) -> list[dict]:
        """Completed uploads of one player, oldest first."""
        with self.lock:
            return [dict(r) for r in self.state.get("cloud_saves", {}).get(player, []) if r.get("size")]

    def all_cloud_saves(self) -> dict:
        with self.lock:
            return {p: [dict(r) for r in lst if r.get("size")] for p, lst in self.state.get("cloud_saves", {}).items()}

    def _cloud_find(self, save_id: int) -> tuple[str, list, dict]:
        for player, lst in self.state.get("cloud_saves", {}).items():
            for r in lst:
                if r["id"] == save_id and r.get("size"):
                    return player, lst, r
        raise ValueError(f"no cloud save #{save_id}")

    def cloud_copy(self, save_id: int, to_player: str) -> dict:
        """Copy a backup to another player's list, as their newest (the one the game offers to restore). The
        upload time is kept, so the game still shows when it was really made."""
        with self.lock:
            if to_player not in self.state.get("players", {}):
                raise ValueError("unknown player")
            src_player, _, r = self._cloud_find(save_id)
            st = self.state
            st["cloud_save_next_id"] = st.get("cloud_save_next_id", 0) + 1
            new = dict(r, id=st["cloud_save_next_id"], key=secrets.token_hex(8), copied_from=save_id)
            dst = self.cloudsave_path(to_player, new["key"])
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.cloudsave_path(src_player, r["key"]), dst)
            st.setdefault("cloud_saves", {}).setdefault(to_player, []).append(new)
            self._save()
            return dict(new)

    def cloud_offer(self, save_id: int) -> dict:
        """Make a backup its player's newest, so Restore To Device gives this one."""
        with self.lock:
            _, lst, r = self._cloud_find(save_id)
            lst.remove(r); lst.append(r)
            self._save()
            return dict(r)

    def cloud_delete(self, save_id: int) -> dict:
        """Remove a backup from the list. The bytes are moved to cloudsave_deleted/, not erased."""
        with self.lock:
            player, lst, r = self._cloud_find(save_id)
            src = self.cloudsave_path(player, r["key"])
            if src.exists():
                d = self.dir / "cloudsave_deleted" / player
                d.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(d / f"{r['id']}_{r['key']}"))
            lst.remove(r)
            self._save()
            return dict(r)

    def cloud_save_by_id(self, save_id: int) -> tuple[str, dict] | None:
        with self.lock:
            for player, lst in self.state.get("cloud_saves", {}).items():
                for r in lst:
                    if r["id"] == save_id and r.get("size"):
                        return player, dict(r)
        return None

    def cloudsave_path(self, member: str, key: str) -> Path:
        # <member> is a numeric member id (uploads before 2026-12-04) or a 12-hex player key.
        is_player = len(member) == 12 and all(c in "0123456789abcdef" for c in member)
        if not ((member.isdigit() or is_player) and key.replace("-", "").isalnum()):
            raise ValueError("bad cloud-save path")
        p = (self.dir / "cloudsave" / member / key).resolve()
        if (self.dir / "cloudsave").resolve() not in p.parents:
            raise ValueError("path escapes data dir")
        return p


class Service:
    """Protocol logic, independent of HTTP so it can be tested directly."""

    def __init__(self, store: Store, base_url: str, game_config_defaults: dict[int, str] | None = None):
        self.store = store
        self.base_url = base_url.rstrip("/")
        self._ctx = threading.local()        # per request: .player (key), set by _sync
        self._mp_finish_cond = threading.Condition()   # guards _mp_finish_cache; held 10532 requests wait on it
        # Defaults from the user's own CC_SeedData.bin (seed file "1"), loaded at start-up, never copied into
        # the repo. state.json "game_config" entries ({"id": "value"}) override them.
        self.game_config_defaults = dict(game_config_defaults or {})
        self.handlers = {
            cc.SUBSYNC_FILE_MANAGER: self._file_manager,
            cc.SUBSYNC_GAME_CONFIG: self._game_config,
            cc.SUBSYNC_SERVER_VARIABLES: self._server_variables,
            cc.SUBSYNC_GSM_UPLOAD_REQUEST: self._gsm_upload_request,
            cc.SUBSYNC_GSM_UPLOAD_DONE: self._gsm_upload_done,
            cc.SUBSYNC_GSM_LIST: self._gsm_list,
            cc.SUBSYNC_GSM_DOWNLOAD: self._gsm_download,
            cc.SUBSYNC_GSM_VALIDATE: lambda m, d: cc.gsm_validate_response(True),
            cc.SUBSYNC_GET_PVP_SERVERS: lambda m, d: cc.pvp_servers_response([]),
            (10480, 5610): self._fetch_gifts,      # cc::GiftManager FetchAdHocGifts (SP-08)
            (10481, 1): self._claim_gifts,         # cc::GiftManager acknowledge (SP-09)
            (10632, 2369): self._promo_code,       # racing code (NW catalogue; reply parsed by 0x15170e0)
            (10449, 2448): self._asset_updates,    # AssetManager updates list (reply parsed by 0x1cd2250, NW-104)
            # Leaderboards (§8.11): the Weekly Time Trial card shows "Connection error" until these answer (run 43).
            # Valid empty boards for now: no rows, own row index -1 (not on the board).
            (10477, 3573): self._leaderboard,
            (10484, 3574): self._leaderboard_groups,
            (10451, 4933): self._race_results,     # UploadResultTask (reply read by 0xf4b874, run 45)
            (10536, 4977): self._mp_schedule,      # OnlineMultiplayerScheduleSync (reply read by 0xf711fc, run 47)
            # OnlineMultiplayerMemberStatusSync: content ignored, non-empty = OK (0xcea000, NW-52); sent on Race Now.
            (10548, 1731): lambda m, d: struct.pack("<I", 1),
            (10626, 2218): self._mp_start_match,   # OnlineMultiplayerStartMatchSync (reply read by 0xce76a8, run 47)
            (10785, 5070): self._mp_pending_matches,   # OnlineMultiplayerSchedule::SyncPendingMatches (0xf755e4, run 48)
            **({} if os.environ.get("RETR0_SALES") == "0" else {(10448, 5440): self._sales}),   # SaleManager (SP-24)
            # FinishedMatch / Disconnection 10532 (reply read by 0xce8e3c). Run 47: with no reply the results
            # screen shows each finisher's own time (rating spinner keeps turning); early replies with fields
            # guessed wrong showed DNF or froze RR3. Fields decoded in run 53 (status/place/time per member).
            # Answered by default since 2026-12-04 (the panel's "Send race results" toggle already defaulted on);
            # RETR0_MP_FINISH_REPLY=0 turns it off.
            **({} if os.environ.get("RETR0_MP_FINISH_REPLY") == "0" else {(10532, 5431): self._mp_finished_match}),
            # Race Teams (run 54; NW-72..78). The client patch removes the social-login gate; teams live in
            # state.json "race_teams". RETR0_RACE_TEAMS=0 leaves every Race Teams request unanswered (as before).
            **({} if os.environ.get("RETR0_RACE_TEAMS") == "0" else {
                (10673, 3645): self._rt_sync,
                (10675, 4465): self._rt_team_info,
                (10669, 3616): self._rt_search,
                (10670, 3607): self._rt_create,
                (10671, 3609): self._rt_join,
                (10674, 2757): self._rt_leave,
                (10687, 2919): self._rt_members, (10672, 2739): self._rt_roster,
                (10690, 2924): self._rt_wall,
                (10689, 2923): self._rt_post,
                (10682, 2822): self._rt_edit,
                (10725, 3511): self._rt_check_name,
            }),
        }
        # Currency packages allowed for preservation grants: product id -> catalogue metadata string, taken from
        # the owner's store catalogue (seed file 12). Set by serve() when --seed-data is given.
        self.grant_packages: dict[int, str] = {}
        # Car database id -> name, from <data-dir>/cars.json (built by tools/car_catalogue.py from the user's own
        # game files); only used for gift popups and the operator's lists. Re-read when the file changes.
        self.cars_path = store.dir / "cars.json"
        self._cars, self._cars_mtime = {}, None

    def _fetch_gifts(self, member: int, payload: bytes) -> bytes:
        """Reply: u32 count, then per gift u32 gift_id, u32 kind, lp, lp, lp (SP-08/SP-10, SP-16).
        The game's gift listener (CC_Helpers::Manager, ELF 0xcd3cfc) switches on the second u32: kind 2 = offerwall
        gift, stored by id with the FIRST string as an unclaimed reward (0x12ed440) and claimed in-game, where
        0x12eda84 parses that string with the store parser; kind 0 goes to 0xcd7844; any other value is dropped
        ("Unsupported Adhoc Gift Type"). The first string is the catalogue metadata ("type:wrench, qty:16, ...").
        Kind 0 (0xcd7844, "Community Management"): string 1 is a ';'-separated reward list, each parsed by the
        store parser (any reward type) and credited at once through the non-purchase award 0xc879fc(r, 0, 1);
        if string 3 is not empty a popup shows string 2 as title and string 3 as message."""
        gifts = self.store.take_gifts_to_offer(self._player())
        out = struct.pack("<I", len(gifts))
        for g in gifts:
            kind = g.get("kind", OFFERWALL_GIFT_KIND)
            out += (struct.pack("<II", g["id"], kind) + cc.lp_string(g["metadata"])
                    + cc.lp_string(g.get("title", "")) + cc.lp_string(g.get("message", "")))
        if gifts:
            log.info("gifts: offering %s", [(g["id"], g["product_id"], g.get("kind", 2)) for g in gifts])
        return out

    # ---- race results and leaderboards (run 45) ----
    def _race_results(self, member: int, payload: bytes) -> bytes:
        """Race result upload 10451/4933: u32 count, then count x 17 i32 records
        (r[0] build 7469, r[1] event id, r[6] time in ms, r[9] car id, r[11] PR as float bits; others UNKNOWN).
        Each player's best (lowest) time per event is kept. Reply (read by 0xf4b874): u32 status (0 = not accepted,
        3 = "cheating, result rejected", anything else accepted), u32 flag (1 = follow-up 0xf4bafc). Without a
        non-empty reply the client keeps re-sending the same results and shows "Connection error"."""
        try:
            (n,) = struct.unpack_from("<I", payload, 0)
            if not 0 < n <= 64 or len(payload) < 4 + n * 68:
                raise ValueError("bad count")
            recs = [struct.unpack_from("<17i", payload, 4 + k * 68) for k in range(n)]
        except (struct.error, ValueError):
            log.warning("race results: malformed 10451 request (%d bytes)", len(payload))
            return struct.pack("<II", 1, 0)
        player = self._player() or f"member{member}"
        for r in recs:
            event, ms, car = r[1], r[6], r[9]
            pr = struct.unpack("<f", struct.pack("<i", r[11]))[0]
            if ms > 0:
                if self.store.record_time(event, player, ms, car, pr):
                    log.info("leaderboard: event %d new best for %s: %d ms (car %d)", event, player, ms, car)
        return struct.pack("<II", 1, 0)

    def _leaderboard(self, member: int, payload: bytes) -> bytes:
        """LeaderBoardSync 10477/3573 request: u32 board, u32 n, n x u32 keys (the event id), u32 x4.
        Reply: u32 own_index, u32, u32, u32 count, main entries. Entry field mapping is provisional (run 45)."""
        try:
            board, n = struct.unpack_from("<II", payload, 0)
            keys = struct.unpack_from(f"<{n}I", payload, 8)
        except struct.error:
            return cc.leaderboard_response(0xFFFFFFFF, 0, 0, [])
        if not keys:
            return cc.leaderboard_response(0xFFFFFFFF, 0, 0, [])
        log.info("leaderboard: board %d keys %s request %s", board, list(keys), payload.hex())
        if board == 2:
            return self._mp_leaderboard()
        rows = [] if self._lb_test().get("no_rows") else self.store.event_times(keys[0])
        me = self._player()
        names = self.store.players()
        entries, own = [], 0xFFFFFFFF
        for rank, (player, rec) in enumerate(rows, 1):
            if player == me:
                own = rank - 1
            name = (names.get(player, {}).get("username") or names.get(player, {}).get("model") or "Racer")[:32]
            # u18: position from 1 (run 46: 0 broke the event page's Global Leaderboard; the list shows position + 1,
            # UNRESOLVED); u84: group lookup; u88: time in ms. u80 (+0x80) is the team: when >= 1 the row label is
            # "[" + s68 (+0x68, team tag) + "] " + name (0xda6cb0), so 0 = no team and no brackets (run 46, verified).
            f = {"u18": rank, "u8c": rec["car"], "f90": rec["pr"], "u84": rank, "u88": rec["ms"], "u80": 0,
                 "s20": "", "s38": "", "s50": "", "s68": "", "s98": ""}
            f.update(self._lb_test().get("entry", {}))          # test overrides (run 46)
            core = cc.lb_core(name, f["u18"], f["s20"], f["s38"], b"", f["s50"])
            # +0x84 is the position: the reward-group lookup (0xce16dc) compares it with the group thresholds
            entries.append(cc.leaderboard_entry_main(core, f["s68"], f["u8c"], f["f90"], f["s98"], f["u84"], f["u88"],
                                                     [], f["u80"]))
        # header (run 46): h1 = leader's time in ms, h2 = number of entrants; with both 0 the event page's
        # Global Leaderboard panel shows "Connection error"
        hdr = {"h1": rows[0][1]["ms"] if rows else 0, "h2": len(rows)}
        hdr.update(self._lb_test().get("header", {}))
        return cc.leaderboard_response(own, hdr["h1"], hdr["h2"], entries[:100])

    def _mp_leaderboard(self) -> bytes:
        """Online Multiplayer leaderboard (run 48): board 2, keys [tournament id "a", 0], sent twice by the card
        (u32 params 1,1,0,0 and 21,0,0,0). Rows = mp_ratings.json, best first. The card's entry callback
        (CreateLeaderboard $_2, 0xa9d000) reads the own row: +0x88 = rating (shown in the card's rating box),
        +0x84 = position (-1 = none). Same row layout as the time-trial board, with the rating where the time is."""
        ratings = sorted(self._mp_ratings().items(), key=lambda kv: -kv[1])
        me = self._player()
        names = self.store.players()
        try:
            race_names = json.loads((self.store.dir / "mp_names.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            race_names = {}
        entries, own = [], 0xFFFFFFFF
        for rank, (player, rating) in enumerate(ratings, 1):
            if player == me:
                own = rank - 1
            name = (names.get(player, {}).get("username") or race_names.get(player)
                    or names.get(player, {}).get("model") or "Racer")[:32]
            # Run 48: with rank (1-based) here the list showed 2, 3, ... (same as the time-trial board), so 0-based.
            core = cc.lb_core(name, rank - 1, "", "", b"", "")
            # +0x84 position: 0-based as well (the core one alone at rank - 1 still showed 2, 3 - run 48).
            entries.append(cc.leaderboard_entry_main(core, "", 0, 0.0, "", rank - 1, rating, [], 0))
        log.info("mp leaderboard: %d rows, own index %s", len(entries), own if own != 0xFFFFFFFF else "-")
        return cc.leaderboard_response(own, ratings[0][1] if ratings else 0, len(ratings), entries[:100])

    def _lb_test(self) -> dict:
        """Optional test switches in <data-dir>/lb_test.json ({"no_rows": true, "no_groups": true}), read on
        every request so leaderboard replies can be varied without a restart."""
        try:
            return json.loads((self.store.dir / "lb_test.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    # Weekly Time Trial reward groups, best first: label, top fraction. Run 46 (emulator): the fractions must increase
    # (best first); in descending order the card shows "Connection error". The card draws group 0 on the right, so
    # this order shows "TOP 100%" (5 Gold) ... "TOP 0.1%" (300 Gold) left to right, as a device that played while the
    # original service ran still shows. Positions go to the first group whose threshold is above them, and every
    # threshold here is open-ended, so every finisher lands in group 0 (TOP 0.1%): rewards come from taking part.
    WTT_GROUPS = (("TOP 0.1%", 0.001), ("TOP 1.5%", 0.015), ("TOP 5%", 0.05), ("TOP 10%", 0.10),
                  ("TOP 25%", 0.25), ("TOP 50%", 0.50), ("TOP 75%", 0.75), ("TOP 100%", 1.0))

    # Online multiplayer schedule reply, in the client's read order (0xf711fc, run 47). The values in the "u"/"p"
    # lists are plain u32s on the wire ("p" ones the client keeps as protected values). Known (run 47): a = tournament
    # id (entry +0, must not be -1); b = seconds left in the tournament (+0x90; 0 = ended); u17[0]/[4]/[8] = the three
    # track ids (+4/+8/+0xc; track id = number at the end of Tracks/data/<name>-<id>.bin.nct); u17[1]/[2]/[3] = laps
    # for leagues 1/2/0 (+0x20/+0x24/+0x28, <1 -> 1); d = track period in seconds (+0xd0, <1 -> 300); c != 0 or
    # p4[1] != 0 is required (0xf75238). The current track is tracks[(server time / period + league) % 3] (0xf74168),
    # so players in different leagues see different tracks unless the three slots are equal: RETR0 gives every
    # league the same track, car group and laps so everyone shares one lobby. The rest is UNKNOWN.
    # <data-dir>/mp_schedule.json, read on every request, overrides any field ("track", "laps", "group" set all 3).
    MP_SCHEDULE_DEFAULT = {
        "status": 4,                 # the client accepts the reply only when this is 4
        "a": 1, "b": None,           # b None = seconds until the end of the week (Monday 00:00 UTC)
        "track": 55, "laps": 1, "group": "OMP_V1370_TOURNAMENT_001",   # group: an onlinemp.dat car group
        "client_rotation": True, "slot_offset": 1,   # the client rotates through the 3 slots itself
        "rotation": [55, 24, 127],  # Catalunya GP, then (run 47 test file) the tracks the two devices first showed
        "p10": [0] * 10,
        "c": 1, "s4": "", "d": 0,
        "u17": [0] * 17,
        "p4": [0, 1, 0, 0],
        "u4": [0] * 4,
    }

    def _mp_start_match(self, member: int, payload: bytes) -> bytes:
        """StartMatch 10626. Request (run 47): u32 0x1d2d, u32 match id, u32, u32, u32, u32, u32 (byte +0x58), u32 n,
        n x (u32 member id, u32 value), u32 car, 4 x f32 car stats, u32 byte. Reply (0xce76a8): u32 status,
        u32 (protected), 4 x u32, u32 (protected), u32, u32 count, per player u32 member id, u32 value, u32 blob
        length (0 = no opponent .cc_cust blob). Result handler 0xf7acd4 (run 47): status != 0; p1 (protected) = track
        id, must be != 0; u4[0] = laps (!= 0); u4[1] -> match +0x120; u4[2] must equal the schedule's tournament id
        (entry +0 = schedule "a", stored at +0x4c4 by the request builder 0xf778dc); else MATCH_CREATION_FAILED.
        Every requested player is echoed."""
        try:
            n = struct.unpack_from("<I", payload, 28)[0]
            players = [struct.unpack_from("<II", payload, 32 + 8 * i) for i in range(min(n, 8))]
        except struct.error:
            players = []
        sched = self._mp_schedule_now(self._mp_room_opened())
        f = {"status": 1, "p1": sched["track"], "u4": [sched["laps"], 1, sched["a"], 0], "p2": 0, "u": 0}
        try:
            f.update(json.loads((self.store.dir / "mp_start.json").read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
        out = struct.pack("<II4III", f["status"], f["p1"], *f["u4"][:4], f["p2"], f["u"])
        out += struct.pack("<I", len(players)) + b"".join(struct.pack("<III", mid, val, 0) for mid, val in players)
        log.info("mp start match: %d players %s", len(players), players)
        return out

    def _mp_finished_match(self, member: int, payload: bytes) -> bytes:
        """FinishedMatch 10532 (also DisconnectionSync, same type; its reply is ignored, 0xce9eb4). Request
        (0xce85dc, run 47: 92 bytes for 2 players): 12 x u32 (match header, +0x58, 0x13e653c, 5 x u32 +0x94..+0xa4),
        u32 n at offset 48, n x (u32 member id, u32 map +0x80, u32 map +0x68, u32 place byte +0x7e), u32, u32.
        Reply (0xce8e3c): the StartMatch header (u32 status, u32 protected, 4 x u32, u32 protected, u32), u32 n,
        n x 6 u32 (member id + five per-member values, meanings UNKNOWN), u32 flag (> 0 sets a result flag).
        Result handler 0x12e3f30 ("OnMatchInfoSyncComplete - OK") needs status != 0, the protected value != 0 and
        u4[0] != 0 - the same checks as StartMatch, so the same header values are sent. PROVISIONAL."""
        players = []
        try:
            n = struct.unpack_from("<I", payload, 48)[0]
            players = [struct.unpack_from("<IIII", payload, 52 + 16 * i) for i in range(min(n, 8))]
        except struct.error:
            pass
        # Merge every device's report for this match (match id = u32 at offset 4) and answer only when every
        # player has a finish time, or 90 s after the first report. Run 47: each device reported as it crossed the
        # line, with itself and the slower car still unfinished, and a reply then showed those rows as DNF. An
        # empty part makes the client resend (seen every 1-3 s).
        # Each device sends its own match id (offset 4), so the merge key is the member list (run 47: keyed
        # by match id the two reports were never merged). Offset 24 = the sender's own slot index (0x13e653c).
        key = tuple(sorted(mid for mid, _, _, _ in players))
        # Run 57 (2026-12-04, emulator header "DNF" with both rows right): an EMPTY reply must not be sent while
        # an opponent is still racing. The reply handler 0x8969e8 (armv7) sets schedule state +0x3e4 = 6 for a
        # valid reply and 7 for an empty one; the RaceCompleteScreen (0x8627a8) ends in state 7 once its 3 s
        # minimum is up, with no results. Then EndRace_FinalTasks (0x8fc814) re-sends 10532 and builds the header
        # at once from the still-missing results (0x89917c = 0 -> "GAMETEXT_DNF"); the table rows are rebuilt
        # every frame (0x8fb968), so they showed the late reply. Seen 14:54: empty reply at 34.208, full one at
        # 37.258 (the FinalTasks re-send). Fix: hold the request (state stays 5 = sent, the screen keeps waiting)
        # until every player has a time, at most RETR0_MP_FINISH_HOLD s (default 20; the client's sync HTTP
        # timeout is passed in from native code and is UNKNOWN; Java default 60 s). The server is threaded and
        # this runs outside the store lock, so the other device's request still gets through.
        hold = float(os.environ.get("RETR0_MP_FINISH_HOLD", "20"))
        cond = self._mp_finish_cond
        with cond:
            now = time.time()
            cache = self.__dict__.setdefault("_mp_finish_cache", {})
            if key in cache and now - cache[key][0] > 600:
                del cache[key]
            first, times = cache.setdefault(key, (now, {}))
            for mid, _, t, _ in players:
                if 0 < t < 0xffffffff:
                    times[mid] = t
            cond.notify_all()
            deadline = now + max(0.0, hold)

            def waiting() -> bool:
                return any(mid not in times for mid, _, _, _ in players) and time.time() - first < 90

            if waiting():
                log.info("mp finished match: holding reply (%d/%d finished, up to %.0f s)",
                         len(times), len(players), hold)
                while waiting() and time.time() < deadline:
                    cond.wait(min(1.0, max(0.01, deadline - time.time())))
            if waiting():
                log.info("mp finished match: waiting (%d/%d finished) - empty reply after %.1f s hold",
                         len(times), len(players), time.time() - now)
                return b""
            if time.time() - now > 0.05:
                log.info("mp finished match: held %.1f s until all %d reported", time.time() - now, len(players))
            times = dict(times)
        players = [(mid, a, times.get(mid, 0xffffffff), x) for mid, a, _, x in players]
        # Places from the race times (run 47: both clients reported place 1 for themselves). 0 / 0xffffffff = DNF.
        finished = sorted((t, mid) for mid, _, t, _ in players if 0 < t < 0xffffffff)
        place_of = {mid: i + 1 for i, (_, mid) in enumerate(finished)}
        players = [(mid, place_of.get(mid, 0), t, x) for mid, _, t, x in players]
        self._mp_rate_match((key, first), [(mid, place_of.get(mid, 0)) for mid, _, _, _ in players])
        sched = self._mp_schedule_now(self._mp_room_opened())
        out = struct.pack("<II4III", 1, sched["track"], sched["laps"], 1, sched["a"], 0, 0, 0)
        # The sender's own row is left out: with no reply the results screen showed the own time correctly
        # (first run 47 race); every reply with an own row (any field values) turned it into DNF.
        # Run 48: the own row stays DNF with it left out (two races) and with an extra member-0 copy of it (race 3,
        # no change), while no reply at all kept the own time. Next test: the final u32 flag (always 1 so far;
        # "> 0 sets a result flag", 0xce8e3c) is sent as 0 - RETR0_MP_FINISH_FLAG overrides. PROVISIONAL.
        # Run 53 (2026-12-03, K1 memory read + armv7 0x8fb968/0x89917c): the own row MUST be sent. The client copies
        # the five fields into OnlineMultiplayerSchedule maps keyed by member id: field 1 -> position (+0x4bc),
        # field 2 -> STATUS (+0x4d4), field 3 -> time (+0x4c8), field 4 -> +0x4ec, field 5 -> +0x4e0. The P2P results
        # builder shows status 0 as "no result" (time -999991, the own-row DNF seen in every race so far) and
        # status 2 or 3 as DNF. Both cars had finished on the K1 (laps 1/1). Earlier own-row tests ran before the
        # two reports were merged, so the own time was still missing then.
        # The builder skips a row whose position is <= 0, so unfinished players get the places after the finishers.
        dnf_place = iter(range(len(finished) + 1, len(players) + 1))
        rows = [(mid, place if place > 0 else next(dnf_place), t, x) for mid, place, t, x in players]
        out += struct.pack("<I", len(rows))
        # Reply per player: member id, then values for the match-info maps +0x50, +0x68, +0x80, +0x98, +0xb0
        # (0xce8e3c / copy 0xce8380). The request builder 0xce85dc reads the same maps through its +0x10 header:
        # its +0x68 map (= info +0x50) holds the race time in ms (-1 = DNF) and its +0x80 map (= info +0x68) the
        # finishing place. Run 47 first sent them swapped and both results screens showed DNF / 00:00.000.
        # Run 47 evidence (screens vs replies): field 1 = finishing place shown in the POS column (a race time
        # there froze RR3 - keep it small); opponents' TIME showed 00:00.000 when field 3 was 0, so field 3 is
        # tried as the race time (ms). Field 2 also gets the time. PROVISIONAL.
        # 22:30 test: (place, time, time, 0, 0) showed every OPPONENT row right (pos + time) but each device's OWN
        # row as DNF. 22:40 with the time in all fields: field 4 or 5 is the RATING column (showed the time) and the
        # own row stayed DNF, so it does not come from this reply. Rating fields back to 0.
        # Field 2 = status: 1 = finished (any value but 0/2/3/4 shows the time), 3 = DNF.
        out += b"".join(struct.pack("<6I", mid, min(place, 16), 1 if 0 < race_ms < 0xffffffff else 3,
                                    race_ms, 0, 0)
                        for mid, place, race_ms, extra in rows)
        out += struct.pack("<I", int(os.environ.get("RETR0_MP_FINISH_FLAG", "0")))
        log.info("mp finished match: request %s; players (member, +0x80, +0x68, place) %s", payload.hex(), players)
        return out

    # Online Multiplayer rating (run 48). The multiplayer card's rating box (0xa9c7b0) shows the schedule's
    # "Player Rating" (schedule +0x1ac, ImGui debug panel 0xf814e4): the parser 0xf711fc reads 12 u32 after "d",
    # then the 5-u32 OnlineStats (schedule +0x1a8..), so u17[12] = "Player Group" (+0x1a8) and u17[13] = "Player
    # Rating" (+0x1ac) - VERIFIED 2026-12-02: u17[12] = 1000 left the card at CURRENT RATING 0. EA's server kept the rating; RETR0 keeps its own:
    # every player starts at MP_RATING_START and each finished match moves it with a multi-player Elo
    # (pairwise, K = MP_RATING_K / (players - 1); DNF = behind every finisher, level with other DNFs).
    # Games send member id 0, and the mp server numbers racers 1, 2, ... by lobby slot, so ratings are kept per
    # player (store player key): mp_udp_logger writes each slot's address to runtime/mp_room.json and the race's
    # member ids are matched to the player last seen from that address.
    # Stored in <data-dir>/mp_ratings.json {player key: rating}. The box also needs the client patch at 0xa9c818
    # (is_logged_in -> 1) and no unsynced matches on the device (answered by _mp_pending_matches), or it keeps
    # showing RATING PENDING.
    MP_RATING_START = 1000
    MP_RATING_K = 32

    def _mp_pending_matches(self, member: int, payload: bytes) -> bytes:
        """SyncPendingMatches 10785/5070 (0xf755e4, run 48). Request: u32 n, n x u32 match id - the schedule's list
        of matches not yet confirmed (schedule +0x6a8, saved in the game). Reply (callback 0xf840b8): u32 n, n x
        u32 match id; every id listed is removed from that list. While the list is not empty the multiplayer card
        shows RATING PENDING (0xa9c7b0). RETR0 keeps no per-match server record, so every match is confirmed."""
        try:
            n = struct.unpack_from("<I", payload, 0)[0]
            ids = list(struct.unpack_from(f"<{min(n, 1024)}I", payload, 4))
        except struct.error:
            log.warning("mp pending matches: malformed request %s", payload.hex())
            return b""
        log.info("mp pending matches: confirming %d (%s)", len(ids), ids)
        return struct.pack(f"<I{len(ids)}I", len(ids), *ids)

    # ---- Race Teams (run 54; NETWORKING_ANALYSIS NW-72..78) ----
    # Every request starts with u32 my_rt_member_id (-1 before the server gave one), u32 rt_local; every reply starts
    # with the member id, which the client keeps (+0x1608). The server gives each player key one id. Teams are kept
    # in state.json "race_teams": {"next_member", "next_team", "members": {key: id}, "teams": {id: team}}.
    # Field layouts marked PROVISIONAL are read from the parsers but their meaning on screen is not yet checked.
    RT_MAX_MEMBERS = 20  # the game shows "n/20"

    def _rt_state(self) -> dict:
        rt = self.store.state.setdefault("race_teams", {})
        rt.setdefault("next_member", 1)
        rt.setdefault("next_team", 1)
        rt.setdefault("members", {})
        rt.setdefault("teams", {})
        return rt

    def _rt_me(self, member: int) -> int:
        """Caller's Race Teams member id (store lock held)."""
        rt = self._rt_state()
        key = self._player() or f"member:{member}"
        if key not in rt["members"]:
            rt["members"][key] = rt["next_member"]
            rt["next_member"] += 1
            self.store._save()
        return rt["members"][key]

    def _rt_name(self, rt_id: int) -> str:
        rt = self._rt_state()
        key = next((k for k, v in rt["members"].items() if v == rt_id), "")
        p = self.store.state.get("players", {}).get(key, {})
        return (p.get("username") or p.get("model") or f"Racer {rt_id}")[:32]

    def _rt_team_of(self, rt_id: int) -> tuple[str, dict] | tuple[None, None]:
        for tid, t in self._rt_state()["teams"].items():
            if rt_id in t["members"]:
                return tid, t
        return None, None

    @staticmethod
    def _rt_header(payload: bytes) -> tuple[int, int]:
        me, local, off = cc.race_teams_parse_header(payload)
        return off, local

    # ---- Race Teams admin (control panel, run 55). Players are shown by Race Teams id and name only. ----
    def admin_race_teams(self) -> dict:
        """GET /retr0/admin/race_teams: every team with its members, and every player that has a Race Teams id."""
        with self.store.lock:
            rt = self._rt_state()
            team_of = {m: tid for tid, t in rt["teams"].items() for m in t["members"]}
            teams = [{"id": int(tid), "name": t.get("name", ""), "tag": t.get("tag", ""), "motto": t.get("motto", ""),
                      "description": t.get("description", ""), "private": bool(t.get("private")),
                      "leader": t.get("leader"), "created": t.get("created", 0), "wall_posts": len(t.get("wall", [])),
                      "members": [{"id": m, "name": self._rt_name(m)} for m in t["members"]]}
                     for tid, t in sorted(rt["teams"].items(), key=lambda kv: int(kv[0]))]
            players = [{"id": i, "name": self._rt_name(i), "team": int(team_of[i]) if i in team_of else None}
                       for i in sorted(rt["members"].values())]
        return {"teams": teams, "players": players, "max_members": self.RT_MAX_MEMBERS}

    def _rt_backup(self, why: str) -> None:
        """Copy state.json to backups/race_teams/ before an admin change (store lock held)."""
        d = self.store.dir / "backups" / "race_teams"
        d.mkdir(parents=True, exist_ok=True)
        if self.store.path.exists():
            shutil.copy2(self.store.path, d / f"state_{time.strftime('%Y%m%d_%H%M%S')}_{why}.json")

    # ---- cloud save backups for the control panel (run 57). The upload keys stay server-side. ----
    def admin_cloud_saves(self) -> dict:
        """GET /retr0/admin/cloud_saves: every player's backups, newest first; "offered" marks the one the game
        gives on Restore To Device. "file" is the local path, for the panel's Save editor import."""
        players = self.store.players()
        out = []
        for key, lst in self.store.all_cloud_saves().items():
            for i, r in enumerate(reversed(lst)):
                out.append({"id": r["id"], "player": key, "username": players.get(key, {}).get("username", ""),
                            "model": players.get(key, {}).get("model", ""), "at": r["at"], "size": r["size"],
                            "summary": r.get("description", ""), "offered": i == 0,
                            "copied_from": r.get("copied_from"),
                            "file": str(self.store.cloudsave_path(key, r["key"]))})
        out.sort(key=lambda s: (s["username"].lower(), s["player"], not s["offered"], -s["at"]))
        return {"saves": out, "players": [{"key": k, "username": v.get("username", ""), "model": v.get("model", "")}
                                          for k, v in sorted(players.items())]}

    def admin_cloud_save(self, q: dict) -> dict:
        """POST /retr0/admin/cloud_save?action=copy&id=N&to=PLAYER | offer&id=N | delete&id=N."""
        action = q.get("action", "")
        try:
            sid = int(q.get("id", ""))
        except ValueError:
            raise ValueError("missing or bad id") from None
        if action == "copy":
            r = self.store.cloud_copy(sid, q.get("to", ""))
        elif action == "offer":
            r = self.store.cloud_offer(sid)
        elif action == "delete":
            r = self.store.cloud_delete(sid)
        else:
            raise ValueError("unknown action")
        log.info("cloud save: admin %s #%d -> #%d", action, sid, r["id"])
        return {"ok": True, "id": r["id"]}

    def admin_race_team(self, q: dict) -> dict:
        """POST /retr0/admin/race_team?action=edit|delete|remove|add|leader&team=ID[&member=ID][&name=..&tag=..
        &motto=..&description=..&private=0|1]. Raises ValueError with a message the panel shows."""
        action, team = q.get("action", ""), str(q.get("team", ""))
        with self.store.lock:
            rt = self._rt_state()
            t = rt["teams"].get(team)
            if t is None:
                raise ValueError(f"no team {team}")
            member = None
            if action in ("remove", "add", "leader"):
                try:
                    member = int(q.get("member", ""))
                except ValueError:
                    raise ValueError("member must be a number") from None
                if member not in rt["members"].values():
                    raise ValueError(f"no player with Race Teams id {member}")
            if action == "edit":
                new = dict(t)
                for k, cap in (("name", 32), ("tag", 4), ("motto", 200), ("description", 500)):
                    if k in q:
                        new[k] = "".join(c for c in q[k] if c.isprintable()).strip()[:cap]
                if "private" in q:
                    new["private"] = q["private"] in ("1", "true", "True")
                if not new["name"] or not new["tag"]:
                    raise ValueError("name and tag cannot be empty")
                for tid, o in rt["teams"].items():
                    if tid != team and o["name"].lower() == new["name"].lower():
                        raise ValueError(f"team {tid} already has the name {o['name']}")
                    if tid != team and o["tag"].lower() == new["tag"].lower():
                        raise ValueError(f"team {tid} already has the tag {o['tag']}")
                self._rt_backup("edit")
                t.update(new)
            elif action == "delete":
                self._rt_backup("delete")
                del rt["teams"][team]
            elif action == "remove":
                if member not in t["members"]:
                    raise ValueError(f"{member} is not on this team")
                self._rt_backup("remove")
                t["members"].remove(member)
                if not t["members"]:
                    del rt["teams"][team]
                elif t["leader"] == member:
                    t["leader"] = t["members"][0]
            elif action == "add":
                if member in t["members"]:
                    raise ValueError(f"{member} is already on this team")
                if len(t["members"]) >= self.RT_MAX_MEMBERS:
                    raise ValueError(f"the team is full ({self.RT_MAX_MEMBERS})")
                self._rt_backup("add")
                otid, other = self._rt_team_of(member)
                if other is not None:                         # move: leave the old team the same way 10674 does
                    other["members"].remove(member)
                    if not other["members"]:
                        del rt["teams"][otid]
                    elif other["leader"] == member:
                        other["leader"] = other["members"][0]
                t["members"].append(member)
            elif action == "leader":
                if member not in t["members"]:
                    raise ValueError(f"{member} is not on this team")
                self._rt_backup("leader")
                t["leader"] = member
            else:
                raise ValueError(f"unknown action {action!r}")
            self.store._save()
        log.info("race teams: admin %s team %s member %s", action, team, member)
        return {"ok": True, "action": action, "team": int(team)}

    def _rt_sync(self, member: int, payload: bytes) -> bytes:
        """10673/3645, reply parsed by 0xfab7e0: member id, u32 goal count, per goal 16 x u32 + lp rewards (team
        competitions). No competitions are run yet: 0 goals."""
        with self.store.lock:
            me = self._rt_me(member)
        return cc.race_teams_reply_prefix(me) + struct.pack("<I", 0)

    def _rt_team_info(self, member: int, payload: bytes) -> bytes:
        """10675/4465 (header, i32 team id, -1 = own team); reply 0xfafcac: member id, u32 state (0 = no team,
        1 = member; 2/3 open other pages), i32 team id. No team: nothing more (a pending invite would follow).
        Team: u32 (+0x1554), lp name, lp tag, lp motto, lp description, u32 leader, bool32 ?, u32 ?,
        u32 (protected +0x178), lp ?, bool32 is_private, u32 ?, u32 ?, u32 (protected +0x190), u32 (+0x1a8)."""
        with self.store.lock:
            me = self._rt_me(member)
            tid, t = self._rt_team_of(me)
            if t is None:
                return cc.race_teams_reply_prefix(me) + struct.pack("<Ii", 0, 0)
            out = cc.race_teams_reply_prefix(me) + struct.pack("<IiI", 1, int(tid), 0)
            out += b"".join(cc.lp_string(t.get(k, "")) for k in ("name", "tag", "motto", "description"))
            out += struct.pack("<iIII", t["leader"], 0, 0, 0) + cc.lp_string("")
            out += struct.pack("<IIIII", int(t.get("private", False)), 0, 0, 0, 0)
            return out

    def _rt_search(self, member: int, payload: bytes) -> bytes:
        """10669/3616 (header, u32 0, u32 ?, i32 utc offset, [lp text]); reply 0xfb46ec: member id, u32 count, per
        team i32 id, lp x4, bool32, u32, u32 (PROVISIONAL: name, tag, motto, description, private, members, 0)."""
        text = ""
        try:
            off, _ = self._rt_header(payload)
            if len(payload) > off + 12:
                text, _ = cc._read_lp(payload, off + 12)
        except (struct.error, ValueError):
            pass
        with self.store.lock:
            me = self._rt_me(member)
            teams = [(tid, t) for tid, t in self._rt_state()["teams"].items()
                     if not text or text.lower() in (t["name"] + " " + t["tag"]).lower()]
        out = cc.race_teams_reply_prefix(me) + struct.pack("<I", len(teams[:50]))
        for tid, t in teams[:50]:
            out += struct.pack("<i", int(tid))
            out += b"".join(cc.lp_string(t.get(k, "")) for k in ("name", "tag", "motto", "description"))
            out += struct.pack("<III", int(t.get("private", False)), len(t["members"]), 0)
        log.info("race teams: search %r -> %d teams", text, len(teams))
        return out

    def _rt_check_name(self, member: int, payload: bytes) -> bytes:
        """10725/3511, create page availability check (sender 0xfb3044, reply 0xfb3328). Request has NO Race Teams
        header: lp name, lp tag. Reply: u32 name status, u32 tag status (0 = available), lp name, lp tag (echoed);
        the page (0xfb0258) gets (name, name ok, tag, tag ok). Until it answers, the page shows spinners and
        CREATE stays disabled."""
        try:
            name, off = cc._read_lp(payload, 0)
            tag, _ = cc._read_lp(payload, off)
        except (struct.error, ValueError):
            log.warning("race teams: malformed name check %s", payload.hex())
            return b""
        with self.store.lock:
            teams = self._rt_state()["teams"].values()
            name_taken = bool(name.strip()) and any(t["name"].lower() == name.strip().lower() for t in teams)
            tag_taken = bool(tag.strip()) and any(t["tag"].lower() == tag.strip().lower() for t in teams)
        log.info("race teams: check name %r taken=%s tag %r taken=%s", name, name_taken, tag, tag_taken)
        return struct.pack("<II", int(name_taken), int(tag_taken)) + cc.lp_string(name) + cc.lp_string(tag)

    def _rt_team_fields(self, tid: str, t: dict) -> dict:
        return {"team_id": int(tid), "u1554": 0, "name": t["name"], "tag": t["tag"], "motto": t.get("motto", ""),
                "description": t.get("description", ""), "leader_member_id": t["leader"],
                "is_private": t.get("private", False)}

    def _rt_create(self, member: int, payload: bytes) -> bytes:
        """10670/3607 (cc.parse_rt_create_request); reply 0xfb3a80 (cc.rt_team_reply). Verified on the emulator
        (run 54): s3 = description, s4 = motto; the reply order (name, tag, motto, description) is right."""
        try:
            req = cc.parse_rt_create_request(payload)
        except (struct.error, ValueError):
            log.warning("race teams: malformed create %s", payload.hex())
            return b""
        log.info("race teams: create request name=%r tag=%r s3=%r s4=%r private=%s g710_4=%d utc=%d zero=%d",
                 req["name"], req["tag"], req["s3"], req["s4"], req["is_private"], req["g710_4"],
                 req["utc_offset_hours"], req["zero"])
        with self.store.lock:
            me = self._rt_me(member)
            rt = self._rt_state()
            name, tag = req["name"].strip()[:32], req["tag"].strip()[:4]
            if self._rt_team_of(me)[1] is not None:
                return cc.rt_team_reply(me, cc.RT_CREATE_GENERIC)
            if any(t["name"].lower() == name.lower() for t in rt["teams"].values()):
                return cc.rt_team_reply(me, cc.RT_CREATE_NAME_TAKEN)
            if any(t["tag"].lower() == tag.lower() for t in rt["teams"].values()):
                return cc.rt_team_reply(me, cc.RT_CREATE_TAG_TAKEN)
            tid = str(rt["next_team"])
            rt["next_team"] += 1
            # Run 54 on screen: the create page sends the description first (s3), then the motto (s4).
            t = rt["teams"][tid] = {"name": name, "tag": tag, "motto": req["s4"][:200],
                                    "description": req["s3"][:500], "private": req["is_private"], "leader": me,
                                    "members": [me], "wall": [], "created": int(time.time())}
            self.store._save()
            log.info("race teams: %s created team %s [%s] (id %s)", me, name, tag, tid)
            return cc.rt_team_reply(me, cc.RT_CREATE_OK, self._rt_team_fields(tid, t))

    def _rt_join(self, member: int, payload: bytes) -> bytes:
        """10671/3609 (header, i32 team id, bool32 ?); reply 0xfb5434: member id, status (RT_STATUS), team."""
        try:
            off, _ = self._rt_header(payload)
            (want,) = struct.unpack_from("<i", payload, off)
        except struct.error:
            return b""
        with self.store.lock:
            me = self._rt_me(member)
            t = self._rt_state()["teams"].get(str(want))
            if self._rt_team_of(me)[1] is not None:
                return cc.rt_team_reply(me, 1, join=True)          # already on a team
            if t is None:
                return cc.rt_team_reply(me, 6, join=True)          # not authorised (no such team)
            if len(t["members"]) >= self.RT_MAX_MEMBERS:
                return cc.rt_team_reply(me, 2, join=True)          # too many members
            t["members"].append(me)
            self.store._save()
            log.info("race teams: %s joined team %s", me, want)
            return cc.rt_team_reply(me, 0, self._rt_team_fields(str(want), t), join=True)

    def _rt_leave(self, member: int, payload: bytes) -> bytes:
        """10674/2757 (header); reply 0xfb6364: member id, u32 ?, lp ?, bool32 is_private, u32 status (0 ok).
        The last member to leave deletes the team; a leaving leader hands over to the next member."""
        with self.store.lock:
            me = self._rt_me(member)
            rt = self._rt_state()
            tid, t = self._rt_team_of(me)
            if t is not None:
                t["members"].remove(me)
                if not t["members"]:
                    del rt["teams"][tid]
                elif t["leader"] == me:
                    t["leader"] = t["members"][0]
                self.store._save()
                log.info("race teams: %s left team %s", me, tid)
            return cc.race_teams_reply_prefix(me) + struct.pack("<I", 0) + cc.lp_string("") + struct.pack("<II", 0, 0)

    def _rt_members(self, member: int, payload: bytes) -> bytes:
        """10687/2919 (header, i32 team id); reply 0xfbbf2c: member id, u32 count, per member u32, u32, lp, lp, lp,
        u32 n + n bytes, lp, u32 (PROVISIONAL: id, role, name, -, -, no blob, -, 0)."""
        with self.store.lock:
            me = self._rt_me(member)
            try:
                off, _ = self._rt_header(payload)
                (want,) = struct.unpack_from("<i", payload, off)
            except struct.error:
                want = -1
            t = self._rt_state()["teams"].get(str(want)) or self._rt_team_of(me)[1]
            ids = list(t["members"]) if t else []
            out = cc.race_teams_reply_prefix(me) + struct.pack("<I", len(ids))
            for i in ids:
                out += struct.pack("<iI", i, 1 if t and i == t["leader"] else 0)
                out += cc.lp_string(self._rt_name(i)) + cc.lp_string("") + cc.lp_string("")
                out += struct.pack("<I", 0) + cc.lp_string("") + struct.pack("<I", 0)
            return out

    def _rt_roster(self, member: int, payload: bytes) -> bytes:
        """10672/2739 (header, u32 a, u32 b; one of them is the team id), sent with 10675 by the team page
        (0xfb19bc). Reply 0xfb2180: member id, u32 0, u32 count, per member u32, u32, lp, lp, lp, u32 n + n bytes,
        lp, u32, bool32, u32, bool32 (PROVISIONAL: id, role, name, -, -, no blob, -, 0, 0, 0, 0)."""
        with self.store.lock:
            me = self._rt_me(member)
            teams = self._rt_state()["teams"]
            t = None
            try:
                off, _ = self._rt_header(payload)
                for v in struct.unpack_from("<ii", payload, off):
                    t = t or teams.get(str(v))
            except struct.error:
                pass
            t = t or self._rt_team_of(me)[1]
            ids = list(t["members"]) if t else []
            out = cc.race_teams_reply_prefix(me) + struct.pack("<II", 0, len(ids))
            for i in ids:
                out += struct.pack("<iI", i, 1 if i == t["leader"] else 0)
                out += cc.lp_string(self._rt_name(i)) + cc.lp_string("") + cc.lp_string("")
                out += struct.pack("<I", 0) + cc.lp_string("") + struct.pack("<IIII", 0, 0, 0, 0)
            return out

    def _rt_wall(self, member: int, payload: bytes) -> bytes:
        """10690/2924 (header, i32 team id); reply 0xfbcf24: member id, u32 count, per message u32, u32, lp, lp,
        u32 n x (...), lp; then u32 (unread count, toaster). No messages are sent yet (layout not yet checked)."""
        with self.store.lock:
            me = self._rt_me(member)
        return cc.race_teams_reply_prefix(me) + struct.pack("<II", 0, 0)

    def _rt_post(self, member: int, payload: bytes) -> bytes:
        """10689/2923 (header, i32 team id, lp message); reply: member id, u32 status (0 ok). Kept for later."""
        try:
            off, _ = self._rt_header(payload)
            text, _ = cc._read_lp(payload, off + 4)
        except (struct.error, ValueError):
            return b""
        with self.store.lock:
            me = self._rt_me(member)
            tid, t = self._rt_team_of(me)
            if t is not None:
                t["wall"] = (t.get("wall", []) + [{"from": me, "text": text[:500], "time": int(time.time())}])[-100:]
                self.store._save()
        return cc.race_teams_reply_prefix(me) + struct.pack("<I", 0)

    def _rt_edit(self, member: int, payload: bytes) -> bytes:
        """10682/2822 (cc.parse_rt_edit_team_request); only the leader may edit. Reply: member id, u32 0."""
        try:
            req = cc.parse_rt_edit_team_request(payload)
        except (struct.error, ValueError):
            return b""
        with self.store.lock:
            me = self._rt_me(member)
            t = self._rt_state()["teams"].get(str(req["team_id"]))
            if t is not None and t["leader"] == me:
                t.update(description=req["description"][:500], motto=req["motto"][:200], private=req["is_private"])
                self.store._save()
        return cc.race_teams_reply_prefix(me) + struct.pack("<I", 0)

    # ---- Sales (STORE_PRESERVATION_GRANTS SP-24) ----
    # Store price slots ("type:adjustable_pack" products of the store catalogue, seed file 12) the server puts packs
    # in. These are the 40 lowest product ids; the LAN client's com.retr0.Catalog lists the same 40 SKUs, so the
    # two lists must change together.
    SALE_SLOTS = (10426, 10427, 10428, 10429, 10430, 10431, 10432, 10433, 10434, 10435, 10437, 10438, 10439, 10440,
                  10441, 10442, 10443, 10444, 10445, 10446, 10467, 10468, 10469, 10470, 10471, 10472, 10473, 10474,
                  10475, 10476, 10605, 10606, 10607, 10608, 10609, 10610, 10611, 10612, 10613, 10614)
    SALE_OFFER_ADJUSTABLE_PACK = 17      # offer type names table 0x1ecef60: 17 "Adjustable Pack", 18 "Rec Pack"
    SALE_OFFER_REC_PACK = 18
    # SP-25: the 33 "type:adhoc" store price slots (10571-10603). Product type 0x21 (adhoc) with contained type
    # rec_pack maps to sale type 18 (0x13989a8). The LAN client's Catalog lists these SKUs too.
    REC_SALE_SLOTS = tuple(range(10571, 10604))
    # Off by default (run 51): type-18 rec pack sales were not shown by the store (emulator, MEDIUM); the game's own
    # Recommended Packs already offer rec packs. RETR0_REC_SALES=N or sales.json rec_packs turns them on to test.
    REC_SALES_PER_WEEK = 0
    SALE_ID_BASE = 9_000_000             # RETR0 sale id = base + pack id (EA's ids were < 10,000)
    WEEK_S = 7 * 24 * 3600

    def _packs(self) -> list:
        """<data dir>/packs.json (built by pack_catalogue.py from the user's own stpks.bin.nct): packs with cars."""
        try:
            packs = json.loads((self.store.dir / "packs.json").read_text(encoding="utf-8"))["packs"]
        except (OSError, ValueError, KeyError) as e:
            log.warning("sales: packs.json not usable (%s); run pack_catalogue.py", e)
            return []
        return [p for p in packs if p.get("cars") and p.get("name")]

    def _rec_packs(self) -> list:
        """<data dir>/recpacks.json (pack_catalogue.py --rec, from the user's own rcpks.bin.nct)."""
        try:
            packs = json.loads((self.store.dir / "recpacks.json").read_text(encoding="utf-8"))["packs"]
        except (OSError, ValueError, KeyError):
            return []
        return [p for p in packs if p.get("cars")]

    def sales_plan(self, now: int | None = None) -> dict:
        """This week's sales: one pack per store slot. <data dir>/sales.json may set {"packs": [pack ids]} (the
        operator's choice, in slot order); otherwise the packs rotate every week (Monday 00:00 UTC), a different
        deterministic selection of car packs each week."""
        now = int(time.time()) if now is None else now
        start = (now - 4 * 86400) // self.WEEK_S * self.WEEK_S + 4 * 86400      # epoch day 0 was a Thursday
        packs = {p["id"]: p for p in self._packs()}
        chosen = []
        try:
            cfg = json.loads((self.store.dir / "sales.json").read_text(encoding="utf-8"))
            chosen = [packs[int(i)] for i in cfg.get("packs", []) if int(i) in packs]
        except (OSError, ValueError):
            pass
        if not chosen and packs:
            week = start // self.WEEK_S
            ids = sorted(packs)
            ordered = sorted(ids, key=lambda i: hashlib.sha256(f"retr0-sales-{week}-{i}".encode()).digest())
            chosen = [packs[i] for i in ordered]
        # RETR0_PACK_SALES=N limits the weekly pack sales (default: one per slot; 0 = off).
        chosen = chosen[:max(0, min(len(self.SALE_SLOTS), int(os.environ.get("RETR0_PACK_SALES", len(self.SALE_SLOTS)))))]
        # Rec (VIP) pack sales: sales.json {"rec_packs": [ids]}, else a weekly rotation; RETR0_REC_SALES=N sets the
        # weekly count (0 = off).
        rec = {p["id"]: p for p in self._rec_packs()}
        rec_chosen = []
        try:
            cfg = json.loads((self.store.dir / "sales.json").read_text(encoding="utf-8"))
            rec_chosen = [rec[int(i)] for i in cfg.get("rec_packs", []) if int(i) in rec]
        except (OSError, ValueError):
            pass
        n_rec = int(os.environ.get("RETR0_REC_SALES", self.REC_SALES_PER_WEEK))
        if not rec_chosen and rec and n_rec > 0:
            week = start // self.WEEK_S
            rec_chosen = [rec[i] for i in sorted(rec, key=lambda i: hashlib.sha256(
                f"retr0-rec-sales-{week}-{i}".encode()).digest())][:n_rec]
        rec_chosen = rec_chosen[:len(self.REC_SALE_SLOTS)]
        return {"start": start, "end": start + self.WEEK_S,
                "sales": [{"slot": slot, "pack": p} for slot, p in zip(self.SALE_SLOTS, chosen)],
                "rec_sales": [{"slot": slot, "pack": p} for slot, p in zip(self.REC_SALE_SLOTS, rec_chosen)]}

    def _sales(self, member: int, payload: bytes) -> bytes:
        """SyncSales 10448/5440. Request empty (0xcf13b0); the reply goes unparsed to the SaleManager callback
        0x1395c14 (RE: SP-24), which reads: u32 count, then per sale
          u32 sale id, str targeted-sale info, str campaign name, u32 start, u32 end, u32 allow local notification,
          u32 allow in notification area, u32 vendor platform (0 = all), u32 offer count, then per offer
          u32 type, u32 item id, f32 value, u32 post-purchase offer seconds, str image URL, u32 adjustable-pack SKU.
        A sale with an empty targeted-sale info string goes straight into the active list (non-empty goes to the
        TargetedSaleManager). Each RETR0 sale has one "Adjustable Pack" offer: item = pack id (stpks.bin), SKU = the
        store slot product; the store parser (0xcee2e0 case 6) turns that product into the pack. Purchases are
        granted free by the store-grant patch (SP-23)."""
        plan = self.sales_plan()
        rows = [(s, self.SALE_OFFER_ADJUSTABLE_PACK) for s in plan["sales"]]
        rows += [(s, self.SALE_OFFER_REC_PACK) for s in plan["rec_sales"]]
        out = struct.pack("<I", len(rows))
        for s, kind in rows:
            p = s["pack"]
            # Rec pack ids are 1000000+, so their sale ids (base + id) cannot clash with store-pack sale ids.
            out += struct.pack("<I", self.SALE_ID_BASE + p["id"]) + cc.lp_string("") + cc.lp_string(p["name"])
            out += struct.pack("<7I", plan["start"], plan["end"], 0, 0, 0, 1, kind)
            out += struct.pack("<IfI", p["id"], 0.0, 0) + cc.lp_string("") + struct.pack("<I", s["slot"])
        log.info("sales: %d pack sales + %d rec pack sales until %s", len(plan["sales"]), len(plan["rec_sales"]),
                 time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(plan["end"])))
        return out

    def _mp_ratings(self) -> dict:
        try:
            return {str(k): int(v) for k, v in json.loads((self.store.dir / "mp_ratings.json").read_text(encoding="utf-8")).items()}
        except (OSError, ValueError, AttributeError):
            return {}

    def _mp_rating(self, player: str | None) -> int:
        return self._mp_ratings().get(player or "", self.MP_RATING_START)

    def _mp_save_names(self, slots: dict):
        """Keep each player's in-game racing name (0x13 SET_PLAYER_NAME, from mp_room.json) for the leaderboard."""
        try:
            members = json.loads((self.store.dir.parent / "mp_room.json").read_text(encoding="utf-8")).get("members", [])
        except (OSError, ValueError, AttributeError):
            return
        path = self.store.dir / "mp_names.json"
        try:
            names = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            names = {}
        for m in members:
            key = slots.get(int(m.get("id", 0)))
            if key and m.get("name"):
                names[key] = str(m["name"])[:32]
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(names, indent=1), encoding="utf-8")
        os.replace(tmp, path)

    def _mp_slot_players(self) -> dict:
        """Race member id (lobby slot + 1) -> store player key, from runtime/mp_room.json slot addresses."""
        try:
            members = json.loads((self.store.dir.parent / "mp_room.json").read_text(encoding="utf-8")).get("members", [])
        except (OSError, ValueError, AttributeError):
            return {}
        players = self.store.state.get("players", {})
        out = {}
        for m in members:
            seen = [(p.get("last_seen", 0), k) for k, p in players.items() if p.get("address") == m.get("address")]
            if seen:
                out[int(m["id"])] = max(seen)[1]
        return out

    def _mp_rate_match(self, match_key, results):
        """results: [(race member id, place)], place 0 = DNF. Applied once per match (match_key)."""
        done = self.__dict__.setdefault("_mp_rated", set())
        if match_key in done or len(results) < 2:
            return
        done.add(match_key)
        slots = self._mp_slot_players()
        if any(m not in slots for m, _ in results) or len({slots[m] for m, _ in results}) != len(results):
            log.warning("mp rating: race members %s not matched to players (%s); ratings unchanged",
                        [m for m, _ in results], slots)
            return
        self._mp_save_names(slots)
        results = [(slots[m], p) for m, p in results]
        ratings = self._mp_ratings()
        r = {m: ratings.get(m, self.MP_RATING_START) for m, _ in results}
        rank = {m: (p if p > 0 else 1000) for m, p in results}       # DNF behind every finisher
        k = self.MP_RATING_K / (len(results) - 1)
        delta = {m: 0.0 for m in r}
        for a, _ in results:
            for b, _ in results:
                if a == b:
                    continue
                expected = 1 / (1 + 10 ** ((r[b] - r[a]) / 400))
                score = 1.0 if rank[a] < rank[b] else 0.5 if rank[a] == rank[b] else 0.0
                delta[a] += k * (score - expected)
        for m in r:
            ratings[m] = max(0, round(r[m] + delta[m]))
        path = self.store.dir / "mp_ratings.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(sorted(ratings.items())), indent=1), encoding="utf-8")
        os.replace(tmp, path)
        log.info("mp rating: %s", ", ".join(f"player {m} {r[m]} -> {ratings[m]}" for m in r))

    def _mp_schedule_now(self, at: float | None = None) -> dict:
        """The schedule for this moment. Track rotation (run 47, owner: "the switch is not happening"): the client
        picks slot (league flag + league + (server time + offset) / period) % 3 (0xf74168, period = d, < 1 ->
        300 s), and two devices in different leagues land on different slots, so different tracks split the
        lobby. The server therefore rotates instead: every period it takes the next track of "rotation" and puts
        it in all three slots; StartMatch/FinishedMatch use the same pick. The client re-requests the schedule
        on entering the screens."""
        f = dict(self.MP_SCHEDULE_DEFAULT)
        try:
            f.update(json.loads((self.store.dir / "mp_schedule.json").read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
        rotation = f.get("rotation") or [f["track"]]
        period = f["d"] if f.get("d", 0) >= 1 else 300
        if f.get("client_rotation"):
            # VERIFIED 2026-11-28 01:33: with three different slots both devices showed the same current and next
            # track and the same countdown; the client's slot = (slot_offset + now // period) % 3 with offset 1
            # (league flag + league for these profiles). The race track must be that slot.
            slots = (rotation * 3)[:3]
            f["track"] = slots[(f.get("slot_offset", 1) + int(at or time.time()) // period) % 3]
        else:
            f["track"] = rotation[int(at or time.time()) // period % len(rotation)]
        return f

    def _mp_room_opened(self) -> float | None:
        """When the mp server's lobby got its first player (runtime/mp_room.json, written by mp_udp_logger).
        Run 47: the race started at 01:40:00, the moment the track rotated, and StartMatch sent the NEW track
        while both lobbies showed the old one. The race track is therefore picked as of the lobby opening."""
        try:
            t = json.loads((self.store.dir.parent / "mp_room.json").read_text(encoding="utf-8"))["opened"]
            return t if time.time() - t < 900 else None
        except (OSError, ValueError, KeyError):
            return None

    def _mp_schedule(self, member: int, payload: bytes) -> bytes:
        f = self._mp_schedule_now()
        if f.get("b") is None:
            now = int(time.time())
            week_end = (now // 86400 - (now // 86400 + 3) % 7 + 7) * 86400   # next Monday 00:00 UTC (1970-01-01 = Thu)
            f["b"] = week_end - now
        f.setdefault("groups", [f["group"]] * 3)
        u17 = list(f["u17"])
        if f.get("client_rotation"):          # test: the client rotates through three different slots itself
            r = (f.get("rotation") or [f["track"]]) * 3
            u17[0], u17[4], u17[8] = r[0], r[1], r[2]
        else:
            u17[0] = u17[4] = u17[8] = f["track"]
        u17[1] = u17[2] = u17[3] = f["laps"]
        if not f.get("rating_fixed"):          # mp_schedule.json may pin u17[13] with "rating_fixed": true
            u17[13] = self._mp_rating(self._player())
        f["u17"] = u17
        u = lambda *v: struct.pack(f"<{len(v)}I", *[x & 0xFFFFFFFF for x in v])
        out = u(f["status"], f["a"], f["b"]) + b"".join(cc.lp_string(g) for g in f["groups"][:3])
        out += u(*f["p10"][:10]) + u(f["c"]) + cc.lp_string(f["s4"]) + u(f["d"]) + u(*f["u17"][:17])
        out += u(*f["p4"][:4]) + u(*f["u4"][:4])
        log.info("mp schedule: track %d, rating %d (player %s), %d-byte reply", f["track"], u17[13], self._player(), len(out))
        return out

    def _leaderboard_groups(self, member: int, payload: bytes) -> bytes:
        """LeaderBoardGroupSync 10484/3574 (reward groups, 0xce1e08). Row: lp label, u32 f32 bits (fraction, the
        client adds 0.005 to the first), u32 position threshold (0xce16dc: a position goes to the first group whose
        threshold is above it; which entry field the client compares is not settled), u32 (meaning UNKNOWN). After a race the client (0xf49f3c) needs at least one group
        or it shows "Connection error", and the card's own-result view reads the player's group (0xeeacfc), so it
        crashes without one. All thresholds are open-ended; the client keeps them increasing itself (capped at the largest)."""
        if self._lb_test().get("no_groups"):
            return cc.leaderboard_group_response(0, 0, [])
        rows = [(label, struct.unpack("<I", struct.pack("<f", frac))[0], 0x7FFFFFFF, 0) for label, frac in self.WTT_GROUPS]
        return cc.leaderboard_group_response(0, 0, rows)

    def _asset_updates(self, member: int, payload: bytes) -> bytes:
        """Asset updates announcement (NW-104). Reply (0x1cd2250): lp list name, lp 32-char MD5 of the list; the
        AssetManager (0x1cd27f0) compares the MD5 with its local copy of that list and fetches the list and its
        files from the CDN when they differ. Announced from <data-dir>/asset_updates/announce.json (written by the
        Weekly Time Trial publisher); an empty part (no announcement) changes nothing on the client."""
        p = self.store.dir / "asset_updates" / "announce.json"
        try:
            a = json.loads(p.read_text(encoding="utf-8"))
            name, md5 = str(a["name"]), str(a["md5"])
        except (OSError, ValueError, KeyError):
            return b""
        if len(md5) != 32:
            log.warning("asset updates: bad md5 in %s", p)
            return b""
        log.info("asset updates: announcing %s %s (request %s)", name, md5, payload.hex())
        return cc.lp_string(name) + cc.lp_string(md5)

    def _promo_code(self, member: int, payload: bytes) -> bytes:
        """Racing code. Request: lp code. Reply (0x15170e0): lp code (echoed; the client compares it), bool32 ok,
        and when ok an lp reward list. In the RETR0 client the racing code is the username setter: the patched
        client already wrote the typed code (minus a leading "NAME ") to doc/retr0_username.txt, so the server
        confirms every non-empty code with no rewards. This server hands out no promo rewards."""
        try:
            (n,) = struct.unpack_from("<I", payload, 0)
            code = payload[4:4 + n]
        except struct.error:
            log.warning("promo: malformed 10632 request (%d bytes)", len(payload))
            return b""
        name = code[5:] if code[:5].lower() == b"name " else code
        ok = len(name) > 0
        log.info("racing code from member %d: %s", member, "username change" if ok else "empty")
        player = self._player()
        if ok and player:
            # Same text the RETR0 client writes to doc/retr0_username.txt; kept so gifts can be sent by username.
            clean = "".join(c for c in name.decode("utf-8", "replace") if c.isprintable()).strip()[:32]
            if clean:
                self.store.set_username(player, clean)
                log.info("player %s is now named %r", player, clean)
        out = cc.lp_string(code) + struct.pack("<I", int(ok))
        return out + cc.lp_string(b"") if ok else out

    def _claim_gifts(self, member: int, payload: bytes) -> bytes:
        """Request (as sent by the client, run 32): u32 count, per gift u32 gift_id, lp reward string, u32 flag.
        Marks the listed gift ids delivered."""
        ids = set()
        try:
            (n,) = struct.unpack_from("<I", payload, 0)
            o = 4
            for _ in range(min(n, 1000)):
                (gid, sl) = struct.unpack_from("<II", payload, o)
                o += 8 + sl + 4
                if o > len(payload):
                    raise struct.error("truncated")
                ids.add(gid)
        except struct.error:
            log.warning("gifts: malformed 10481 request (%d bytes)", len(payload))
        claimed = self.store.claim_gifts(ids, self._player())
        log.info("gifts: client acknowledged %s; marked delivered %s", sorted(ids), claimed)
        return b""

    def grant(self, product_id: int, source: str, target: str | None = None) -> int:
        """Queue a preservation grant for an allowed currency package. The amount comes only from the catalogue.
        Gold goes as a kind-2 offerwall gift (claimed from Notifications, SP-16). R$ and M$ go as kind-0 gifts,
        credited at once with a RETR0 popup: the kind-2 claim (0x12eda84) credits Gold only and drops anything
        else ("Unsupported Offerwall Reward", SP-17)."""
        meta = self.grant_packages.get(product_id)
        if meta is None:
            raise ValueError(f"product {product_id} is not an allowed currency package")
        if meta.startswith(OFFERWALL_GIFT_TYPES):
            gid = self.store.queue_gift(product_id, meta, source, kind=OFFERWALL_GIFT_KIND, target=target)
        else:
            kind_tag = meta.split(",")[0].strip()
            qty = next((p.split(":", 1)[1].strip() for p in meta.split(",") if p.strip().startswith("qty:")), "")
            amount = f"{int(qty):,} " if qty.isdigit() else ""
            gid = self.store.queue_gift(product_id, meta, source, kind=COMMUNITY_GIFT_KIND, title="RETR0",
                                        message=f"Preservation grant: {amount}{CURRENCY_NAMES.get(kind_tag, '')}".strip(),
                                        target=target)
        log.info("grant queued: gift %d = product %d (%s) from %s", gid, product_id, meta, source)
        return gid

    def grant_custom(self, rewards: list[tuple[str, int]], source: str, message: str = "",
                     target: str | None = None) -> int:
        """Queue an operator-defined gift: a list of (type, value) with type in CUSTOM_GIFT_TYPES (value = amount for
        currencies, car database id for cars). Sent as one kind-0 community gift, so the client credits every
        entry at once through the store parser (0xcee2e0, StoreProducts.cpp: currencies read "qty", car types
        read "id") and shows a RETR0 popup."""
        if not rewards or len(rewards) > 20:
            raise ValueError("give 1 to 20 rewards")
        parts, labels = [], []
        for kind, value in rewards:
            spec = CUSTOM_GIFT_TYPES.get(kind)
            if spec is None:
                raise ValueError(f"unsupported reward type {kind!r} (allowed: {', '.join(CUSTOM_GIFT_TYPES)})")
            key, limit, label = spec
            if not isinstance(value, int) or not 0 < value <= limit:
                raise ValueError(f"{kind}: {key} must be a whole number from 1 to {limit:,}")
            parts.append(f"type:{kind}, {key}:{value}")
            labels.append((self.car_names.get(value) or f"car #{value}") if key == "id" else f"driver level {value}" if kind == "driver_level"
                          else f"{value:,} {label}")
        meta = ";".join(parts)
        text = message.strip()[:200] or "Preservation grant: " + ", ".join(labels)
        gid = self.store.queue_gift(0, meta, source, kind=COMMUNITY_GIFT_KIND, title="RETR0", message=text,
                                    target=target)
        log.info("custom grant queued: gift %d = %s from %s", gid, meta, source)
        return gid

    @staticmethod
    def server_value() -> int:
        # The u32 both replies hand to the same CloudCell sub-object. [likely] server time; unverified.
        return int(time.time()) & 0xFFFFFFFF

    @property
    def car_names(self) -> dict[int, str]:
        try:
            m = self.cars_path.stat().st_mtime
        except OSError:
            return {}
        if m != self._cars_mtime:
            try:
                rows = json.loads(self.cars_path.read_text(encoding="utf-8"))["cars"]
                self._cars = {int(r["id"]): str(r["name"])[:80] for r in rows}
            except (OSError, ValueError, KeyError, TypeError) as e:
                log.warning("cars.json unreadable: %s", e)
                self._cars = {}
            self._cars_mtime = m
        return self._cars

    def _player(self) -> str | None:
        return getattr(self._ctx, "player", None)

    def resolve_targets(self, to: str = "", to_name: str = "") -> list:
        """Who a gift goes to: '' = the first game that asks (the old behaviour); 'all' = one copy per known
        player; a player key; or a username (to_name, case-insensitive, must match exactly one player)."""
        players = self.store.players()
        if to_name.strip():
            keys = self.store.find_players(to_name)
            if not keys:
                raise ValueError(f"no player is named {to_name.strip()!r} (a player's name is learned when they "
                                 "set it with Enter Racing Code)")
            if len(keys) > 1:
                raise ValueError(f"{len(keys)} players are named {to_name.strip()!r}; pick one from the player list")
            return keys
        to = to.strip()
        if to == "all":
            if not players:
                raise ValueError("no players have connected yet")
            return sorted(players)
        if to:
            if to not in players:
                raise ValueError(f"unknown player {to!r}")
            return [to]
        return [None]

    def player_list(self) -> list[dict]:
        pending = self.store.pending_gifts()
        out = []
        for k, v in self.store.players().items():
            out.append({"key": k, "username": v.get("username", ""), "model": v.get("model", ""),
                        "address": v.get("address", ""), "first_seen": v.get("first_seen", 0),
                        "last_seen": v.get("last_seen", 0),
                        "pending_gifts": sum(1 for g in pending if g.get("target") == k)})
        return sorted(out, key=lambda p: -p["last_seen"])

    # ---- control panel views (read-only; run 53). Never include salt, tokens or device ids. ----
    def _admin_pack(self, p: dict) -> dict:
        return {"id": p.get("id"), "name": p.get("name", ""), "cars": list(p.get("cars", [])),
                "car_names": [self.car_names.get(c) or f"car #{c}" for c in p.get("cars", [])],
                "rs": p.get("a", 0), "gold": p.get("b", 0), "ms": p.get("c", 0)}

    def admin_sales(self) -> dict:
        """GET /retr0/admin/sales: this week's plan as the game receives it, and where it comes from."""
        plan = self.sales_plan()
        source = "rotation"
        try:
            cfg = json.loads((self.store.dir / "sales.json").read_text(encoding="utf-8"))
            ids = {p["id"] for p in self._packs()}
            if any(int(i) in ids for i in cfg.get("packs", [])):
                source = "sales.json"
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        return {"start": plan["start"], "end": plan["end"], "source": source,
                "pack_sales_limit": os.environ.get("RETR0_PACK_SALES", ""),
                "rec_sales_per_week": int(os.environ.get("RETR0_REC_SALES", self.REC_SALES_PER_WEEK)),
                "sales": [{"slot": s["slot"], "pack": self._admin_pack(s["pack"])} for s in plan["sales"]],
                "rec_sales": [{"slot": s["slot"], "pack": self._admin_pack(s["pack"])} for s in plan["rec_sales"]]}

    def admin_times(self) -> list[dict]:
        """GET /retr0/admin/times: best time per player per event, fastest first, with names."""
        players = self.store.players()
        with self.store.lock:
            events = sorted(self.store.state.get("times", {}))
        out = []
        for ev in events:
            rows = []
            for rank, (key, rec) in enumerate(self.store.event_times(int(ev)), 1):
                rows.append({"rank": rank, "player": key, "username": players.get(key, {}).get("username", ""),
                             "ms": rec.get("ms", 0), "car": rec.get("car", 0),
                             "car_name": self.car_names.get(rec.get("car", 0), ""), "pr": rec.get("pr", 0),
                             "at": rec.get("at", 0)})
            out.append({"event": int(ev), "rows": rows})
        return out

    @staticmethod
    def device_model(user_agent: str) -> str:
        """'... (Linux; U; Android 14; sdk_gphone64_x86_64 Build/UE1A...)' -> 'sdk_gphone64_x86_64'."""
        import re
        m = re.search(r"Android [^;)]*;\s*([^;)]+?)(?:\s+Build/|\))", user_agent or "")
        return m.group(1).strip()[:48] if m else ""

    def handle_post(self, raw: bytes, user_agent: str = "", address: str = "") -> bytes:
        body = cc.unwrap(raw)
        try:
            req = cc.parse_sync_request(body)
        except ValueError:
            req = None
        if req is not None:
            model = self.device_model(user_agent)
            key = self.store.player_key(req["tags"], model)
            self.store.seen_player(key, model, address)
            self._ctx.player = key
            try:
                return cc.wrap_request(self._sync(req))
            finally:
                self._ctx.player = None
        try:
            auth = cc.parse_auth_request(body)
        except ValueError as e:
            raise ValueError(f"neither a sync nor an auth request: {e}") from None
        return cc.wrap_request(self._auth(auth))

    def _auth(self, req: dict) -> bytes:
        device = self.store.device_key(req["ids"], req["strings"])
        member_id, token = self.store.authenticate(device)
        log.info("auth: state=%s -> member %d", cc.AUTH_STATES[req["state"]] if req["state"] < 9 else req["state"],
                 member_id)
        return cc.auth_success_reply(member_id, token, TOKEN_TIMEOUT_S, value=self.server_value())

    def _sync(self, req: dict) -> bytes:
        member = self.store.token_member(req["token"])
        if member is None or member != req["member_id"]:
            log.warning("sync with unknown token or member mismatch (member %d); answering anyway",
                        req["member_id"])
            member = req["member_id"]
        parts = []
        for sub_type, param, payload in req["subsyncs"]:
            h = self.handlers.get((sub_type, param))
            part = h(member, payload) if h else b""
            log.info("sub-sync %d/%d: %d-byte request -> %s", sub_type, param, len(payload),
                     f"{len(part)}-byte reply" if h else "empty part (no handler)")
            parts.append(part)
        # Echo the member id the client sent, so the header never reports a member change (CloudCell
        # LegacyManager 0x1cfb784). Before 2026-11-19 the header was missing and the client read the first
        # reply parts as these fields (garbage member ids, empty sub-sync replies, UnpackData asserts).
        return cc.sync_response_body(parts, value=self.server_value(), member_id=req["member_id"])

    def _file_manager(self, member: int, payload: bytes) -> bytes:
        """Send published files whose version differs from what the client reports. The client already has
        the seed files from its own CC_SeedData.bin; only files published here are pushed. Files the client
        did not list are pushed too. Nothing is ever deleted."""
        try:
            client = dict(cc.parse_file_manager_request(payload))
        except (struct.error, ValueError):
            log.warning("unreadable FileManager request (%d bytes); sending no changes", len(payload))
            client = {}
        updates = []
        for name, ver in sorted(self.store.published_files().items()):
            if client.get(name) != ver:
                updates.append((False, name, ver, self.store.file_payload(name)))
                log.info("FileManager: pushing %s v%d (client has %s)", name, ver, client.get(name, "none"))
        return cc.file_manager_response(updates) if updates else b""

    def _game_config(self, member: int, payload: bytes) -> bytes:
        values = dict(self.game_config_defaults)
        with self.store.lock:
            values.update({int(k): str(v) for k, v in self.store.state.get("game_config", {}).items()})
        return cc.game_config_response(values)

    def _server_variables(self, member: int, payload: bytes) -> bytes:
        return cc.server_variables_response(self.store.server_variables())

    # ---- cloud save backups (NETWORKING_ANALYSIS §8.15). Kept per player (device key), not per member id:
    # every client here reports member 0. Each player sees only their own newest backup.
    def _gsm_upload_request(self, member: int, payload: bytes) -> bytes:
        player = self._player()
        if player is None:
            key = secrets.token_hex(8)
            return cc.gsm_upload_response(key, f"{self.base_url}{CLOUDSAVE_PREFIX}{member}/{key}")
        try:
            flag, desc, note = cc.parse_gsm_upload_request(payload)
        except (ValueError, struct.error, IndexError):
            flag, desc, note = 0, "", ""
        rec = self.store.cloud_upload_slot(player, flag, desc, note)
        log.info("cloud save: upload slot %d for %s (%r)", rec["id"], player, desc[:80])
        return cc.gsm_upload_response(rec["key"], f"{self.base_url}{CLOUDSAVE_PREFIX}{player}/{rec['key']}")

    def _gsm_upload_done(self, member: int, payload: bytes) -> bytes:
        try:
            key, put_ok = cc.parse_gsm_upload_done(payload)
        except (ValueError, struct.error, IndexError):
            return struct.pack("<I", 0)
        player = self._player()
        ok = put_ok and player is not None and any(s["key"] == key for s in self.store.cloud_saves(player))
        log.info("cloud save: upload %s confirmed by %s -> %s", key, player, "ok" if ok else "FAILED")
        return struct.pack("<I", int(ok))

    def _gsm_list(self, member: int, payload: bytes) -> bytes:
        player = self._player()
        saves = self.store.cloud_saves(player) if player else []
        if not saves:
            return cc.gsm_list_response([])
        s = saves[-1]
        name = self.store.players().get(player, {}).get("username", "") or "RETR0"
        entry = {"id": s["id"], "at": s["at"], "description": s["description"], "note": s["note"],
                 "url": f"{self.base_url}{CLOUDSAVE_PREFIX}{player}/{s['key']}"}
        return cc.gsm_list_response([(name, [entry])])

    def _gsm_download(self, member: int, payload: bytes) -> bytes:
        try:
            found = self.store.cloud_save_by_id(cc.parse_gsm_download_request(payload))
        except (ValueError, struct.error, IndexError):
            found = None
        # Only the asking player's own backups.
        if found is None or found[0] != self._player():
            return cc.gsm_download_response(False, b"")
        p = self.store.cloudsave_path(found[0], found[1]["key"])
        return cc.gsm_download_response(True, p.read_bytes()) if p.exists() else cc.gsm_download_response(False, b"")


def make_handler(service: Service):
    class Handler(BaseHTTPRequestHandler):
        server_version = "RETR0-local/0.1"
        # HTTP/1.1 keep-alive: the client closes the connection, not the server. On the development
        # machine a server-initiated close on loopback was frequently delivered to the client as a
        # connection reset before it had read the response (reproduced with the stdlib server alone).
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # route through logging, without client identity data
            log.debug("http %s", fmt % args)

        def _send(self, code: int, data: bytes = b"", ctype="application/octet-stream"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _body(self) -> bytes:
            n = int(self.headers.get("Content-Length", "0"))
            if n > 64 * 1024 * 1024:
                raise ValueError("body too large")
            return self.rfile.read(n)

        def do_POST(self):
            try:
                body = self._body()          # always consume the body, so the connection stays usable
            except ValueError:
                self.close_connection = True
                return self._send(413)
            if self.path.split("?")[0] == "/retr0/admin/gift":
                # Operator-only: reachable on this service's own port from this PC. The emulator only reaches the
                # recorder (adb reverse 8780), which forwards CC_Sync.php and cloud saves, never this path.
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    return self._send(403)
                from urllib.parse import parse_qs, urlsplit
                q = parse_qs(urlsplit(self.path).query)
                try:
                    targets = service.resolve_targets(q.get("to", [""])[0], q.get("to_name", [""])[0])
                    ids = []
                    for target in targets:
                        if "product" in q:
                            ids.append(service.grant(int(q["product"][0]), source="admin", target=target))
                        else:
                            # custom: ?gold=N&money=N&mdollars=N&car=ID (car may repeat)&level=N, optional &message=...
                            names = {"gold": "wrench", "wrench": "wrench", "money": "money", "rdollars": "money",
                                     "mdollars": "mdollars", "car": "car", "level": "driver_level",
                                     "driver_level": "driver_level"}
                            rewards = [(names[k], int(v)) for k, vs in q.items() if k in names for v in vs]
                            ids.append(service.grant_custom(rewards, source="admin",
                                                            message=q.get("message", [""])[0], target=target))
                except ValueError as e:
                    return self._send(400, str(e).encode())
                return self._send(200, json.dumps({"gift_id": ids[0], "gift_ids": ids,
                                                   "targets": [t or "" for t in targets]}).encode())
            if self.path.split("?")[0] == "/retr0/admin/username":
                # Operator-only, like the gift endpoint: ?to=PLAYER_KEY&name=NAME. client.ps1 play uses it to copy the
                # name in the device's doc/retr0_username.txt (names set before the server kept them, run 46).
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    return self._send(403)
                from urllib.parse import parse_qs, urlsplit
                q = parse_qs(urlsplit(self.path).query)
                key, name = q.get("to", [""])[0], q.get("name", [""])[0]
                clean = "".join(c for c in name if c.isprintable()).strip()[:32]
                if key not in service.store.players() or not clean:
                    return self._send(400, b"unknown player or empty name")
                service.store.set_username(key, clean)
                log.info("player %s is now named %r (admin)", key, clean)
                return self._send(200, json.dumps({"key": key, "username": clean}).encode())
            admin_posts = {"/retr0/admin/race_team": service.admin_race_team,
                           "/retr0/admin/cloud_save": service.admin_cloud_save}
            if self.path.split("?")[0] in admin_posts:
                # Operator-only, like the gift endpoint. Query values: see admin_race_team / admin_cloud_save.
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    return self._send(403)
                from urllib.parse import parse_qs, urlsplit
                q = {k: v[0] for k, v in parse_qs(urlsplit(self.path).query, keep_blank_values=True).items()}
                try:
                    return self._send(200, json.dumps(admin_posts[self.path.split("?")[0]](q)).encode(),
                                      "application/json")
                except ValueError as e:
                    return self._send(400, str(e).encode())
            if not self.path.split("?")[0].endswith("CC_Sync.php"):
                return self._send(404)
            # The CDN proxy (recorder_server) sets X-RETR0-Client to the device's address; only trust it from this PC.
            local = self.client_address[0] in ("127.0.0.1", "::1")
            address = (self.headers.get("X-RETR0-Client", "") if local else "") or self.client_address[0]
            try:
                self._send(200, service.handle_post(body, self.headers.get("User-Agent", ""), address[:64]))
            except ValueError as e:
                log.warning("bad request: %s", e)
                self._send(400)

        def _cloudsave(self):
            rest = self.path.split("?")[0][len(CLOUDSAVE_PREFIX):].split("/")
            if len(rest) != 2:
                raise ValueError("bad cloud-save path")
            return service.store.cloudsave_path(*rest)

        def do_PUT(self):
            try:
                body = self._body()
            except ValueError:
                self.close_connection = True
                return self._send(413)
            if not self.path.startswith(CLOUDSAVE_PREFIX):
                return self._send(404)
            try:
                p = self._cloudsave()
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(body)
                player, key = self.path.split("?")[0][len(CLOUDSAVE_PREFIX):].split("/")
                if service.store.cloud_upload_done(player, key, len(body)):
                    log.info("cloud save: stored %d bytes for %s", len(body), player)
                self._send(200)
            except ValueError:
                self._send(400)

        def do_GET(self):
            admin_views = {"/retr0/admin/players": service.player_list,
                           "/retr0/admin/cars": lambda: [{"id": k, "name": v} for k, v in sorted(service.car_names.items())],
                           "/retr0/admin/sales": service.admin_sales,
                           "/retr0/admin/times": service.admin_times,
                           "/retr0/admin/race_teams": service.admin_race_teams,
                           "/retr0/admin/cloud_saves": service.admin_cloud_saves,
                           "/retr0/admin/server_variables": service.store.server_variables}
            if self.path.split("?")[0] in admin_views:
                if self.client_address[0] not in ("127.0.0.1", "::1"):   # operator-only, like the gift endpoint
                    return self._send(403)
                data = admin_views[self.path.split("?")[0]]()
                return self._send(200, json.dumps(data).encode(), "application/json")
            if not self.path.startswith(CLOUDSAVE_PREFIX):
                return self._send(404)
            try:
                p = self._cloudsave()
            except ValueError:
                return self._send(400)
            if not p.exists():
                return self._send(404)
            self._send(200, p.read_bytes())

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # A client closing its keep-alive connection surfaces as a reset; that is not an error.
        if isinstance(sys.exc_info()[1], (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
            return
        super().handle_error(request, client_address)


def _add_seed_decoder_path() -> None:
    """seed_data_decode.py lives in SCRIPTS/ in the project, or next to this service's folder in the server package."""
    here = Path(__file__).resolve()
    for p in (here.parents[1], here.parents[3] / "SCRIPTS"):
        if (p / "seed_data_decode.py").is_file() and str(p) not in sys.path:
            sys.path.insert(0, str(p))


def load_currency_packages(seed_path: str) -> dict[int, str]:
    """Allowed preservation-grant packages: Gold (type:wrench), R$ (type:money) and M$ (type:mdollars) products
    of the owner's store catalogue (seed file 12, NW-91), product id -> metadata string."""
    _add_seed_decoder_path()
    import seed_data_decode as sd
    data = Path(seed_path).read_bytes()
    cat = sd.parse_store_catalogue(sd.seed_blob(data, sd.parse(data), "12"))
    prods = cat["products"] if isinstance(cat, dict) else cat
    out = {}
    for p in prods:
        meta = str(p.get("metadata", ""))
        kind = meta.split(",")[0].strip()
        if kind in ("type:wrench", "type:money", "type:mdollars") and "qty:" in meta:
            out[int(p["product_id"])] = meta
    return out


def load_seed_game_config(seed_path: str) -> dict[int, str]:
    """Game-config defaults from the user's CC_SeedData.bin (SCRIPTS/seed_data_decode.py)."""
    _add_seed_decoder_path()
    import seed_data_decode as sd
    data = Path(seed_path).read_bytes()
    return sd.parse_game_config(sd.seed_blob(data, sd.parse(data), "1"))["values"]


def publish_files(store: Store, pairs: list[str], seed_names: list[str], seed_path: str | None) -> None:
    for item in pairs:
        name, sep, path = item.partition("=")
        if not sep:
            raise SystemExit(f"--publish expects NAME=PATH, got {item!r}")
        log.info("published %s v%d", name, store.publish_file(name, Path(path).read_bytes()))
    if seed_names:
        if not seed_path:
            raise SystemExit("--publish-from-seed needs --seed-data")
        _add_seed_decoder_path()
        import seed_data_decode as sd
        data = Path(seed_path).read_bytes()
        entries = {e["name"]: e for e in sd.parse(data) if e["type"] == "file"}
        for name in seed_names:
            e = entries.get(name)
            if e is None:
                raise SystemExit(f"{name!r} is not in the seed archive")
            ver = store.publish_file(name, data[e["offset"]: e["offset"] + e["size"]])
            log.info("published seed file %s v%d", name, ver)


def serve(host: str, port: int, data_dir: str, tls_cert: str | None = None, tls_key: str | None = None,
          public_base: str | None = None, seed_data: str | None = None) -> ThreadingHTTPServer:
    """Create the server. With tls_cert/tls_key it speaks HTTPS: the client always syncs over HTTPS
    (port constant 443 in .rodata, NETWORKING_ANALYSIS NW-85) and its CloudCell TLS trust manager accepts
    any certificate (K-16), so a locally generated self-signed certificate is sufficient.
    public_base overrides the base URL handed out for cloud-save uploads (e.g. the address as the device
    sees it through a port forward)."""
    store = Store(data_dir)
    httpd = _Server((host, port), None)
    scheme = "http"
    if tls_cert:
        import ssl
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(tls_cert, tls_key)
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
        scheme = "https"
    defaults = load_seed_game_config(seed_data) if seed_data else None
    service = Service(store, public_base or f"{scheme}://{host}:{httpd.server_address[1]}", defaults)
    if seed_data:
        service.grant_packages = load_currency_packages(seed_data)
        log.info("preservation grants: %d currency packages from the store catalogue", len(service.grant_packages))
    httpd.RequestHandlerClass = make_handler(service)
    start_wtt_auto(Path(data_dir))
    return httpd


def start_wtt_auto(data_dir: Path, first_delay: float = 60, every: float = 6 * 3600):
    """Weekly Time Trial top-up (wtt_publish.Publisher.auto): when switched on in the panel, keeps a random schedule
    going. Runs a minute after start and then every 6 hours in a daemon thread; never stops the server."""
    root = data_dir.resolve().parent.parent              # <server>/runtime/sync_data -> <server>
    if not (root / "client" / "apk").is_dir():
        return None

    def loop():
        import time as _t
        _t.sleep(first_delay)
        while True:
            try:
                here = str(Path(__file__).resolve().parent)   # the server may start us with -I (no script folder)
                if here not in sys.path:
                    sys.path.insert(0, here)
                import wtt_publish
                res = wtt_publish.Publisher(root).auto()
                if res.get("auto") == "topped up":
                    log.info("weekly time trials: added %d random weeks and published %s", res["added"], res["list_md5"])
            except Exception as e:                       # noqa: BLE001 - background helper, log and carry on
                log.warning("weekly time trials auto top-up failed: %s", e)
            _t.sleep(every)

    t = threading.Thread(target=loop, name="wtt-auto", daemon=True)
    t.start()
    return t


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8780)
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--tls-cert", help="PEM certificate: serve HTTPS (the client syncs over HTTPS)")
    ap.add_argument("--tls-key", help="PEM private key for --tls-cert")
    ap.add_argument("--public-base", help="base URL the device should use for cloud-save uploads")
    ap.add_argument("--log-file", help="also write the log to this file")
    ap.add_argument("--seed-data", help="your CC_SeedData.bin: serve its game-config defaults (sub-sync 10631)")
    ap.add_argument("--publish", action="append", default=[], metavar="NAME=PATH",
                    help="publish a FileManager file (pushed through sub-sync 13/448); bumps its version")
    ap.add_argument("--publish-from-seed", action="append", default=[], metavar="NAME",
                    help="publish a file exactly as stored in --seed-data (e.g. 12 = store catalogue)")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    handlers = [logging.StreamHandler()]
    if a.log_file:
        handlers.append(logging.FileHandler(a.log_file, encoding="utf-8"))
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(message)s", handlers=handlers)
    if a.host not in ("127.0.0.1", "localhost", "::1"):
        log.warning("listening on %s, not loopback", a.host)
    publish_files(Store(a.data_dir), a.publish, a.publish_from_seed, a.seed_data)
    httpd = serve(a.host, a.port, a.data_dir, a.tls_cert, a.tls_key, a.public_base, a.seed_data)
    scheme = "https" if a.tls_cert else "http"
    log.info("RETR0 local service on %s://%s:%d (data: %s)", scheme, a.host, httpd.server_address[1], a.data_dir)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
