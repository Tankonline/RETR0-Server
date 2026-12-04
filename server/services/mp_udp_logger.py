"""Project RETR0 - online-multiplayer server for RR3 14.0.1 (run 47). Independently operated; binds 127.0.0.1 by
default (--lan: all interfaces, home-network senders only). Records every datagram to a JSON-lines log.

Ports (UDP): master 60000 (the game's 0037-mp6.cloudcell.com:60000, pointed here by the RETR0 DNS / K1 hosts file),
game 60001 (matchmaking), room 60002 (the one shared room). Devices reach this PC as 10.0.2.2 (emulator NAT) or by
the PC's LAN address.

fmRUDP framing (libRealRacing3 arm64; little-endian; first byte = packet type): Init 0 (u8 0, u32 version 2,
u32 client token); InitAck 1 (u8 1, u32; client handler 0x1469878 does not check it); Abort 2; Data 3 (parse
0x146bbb0: u8 3, u32 token, u8 flags [bit 2 = ack me], u32 sequence, payload); DataAck 4 (u8 4, u32 token,
u32 sequence; client matches the sequence). Our Data packets echo the client's token, use flags 7 and our own
sequence from 0 per connection.

Messages = Data payloads, first byte = type (names: .data.rel.ro 0x1e52c78). Strings are u8-length; addresses are
u32 IPv4 + u16 port, both little-endian integers (reader 0x14635f0 byte-swaps them into a sockaddr).
  0x19 REQUEST_SERVER_LIST (client -> master) -> 0x1a GAME_SERVER_LIST: u8-len host, u16 port (handler 0xbb26bc)
  0x24 JOIN_PUBLIC_ROOM (client -> game: u8 league?, u16 ffff, u32 id) -> 0x17 ROOM_FOUND: address (0xbb311c; the
       client disconnects and connects to that address)
  0x3b REQUEST_ROOM_PLAYER_COUNT (u8, u32) -> 0x3b reply u8, u32, u32 (0xbb31e8; reply layout PROVISIONAL:
       request echoed + player count)
  0x37 FORWARDING_PACKET_FROM_PLAYER: address of the sending player + that player's message (0xbb31ac: the client
       handles the inner message as if it came from that player); lobby/race messages are relayed this way.
The room part is a first, provisional relay: everything a room member sends (except join/count requests) goes to
the other members wrapped in 0x37, and a newcomer gets the members' last name/member id/car/points/settings.

Usage: python -I 08_TESTING/runtime/mp_udp_logger.py [--bind 127.0.0.1] [--port 60000] [--game-port 60001]
                                                     [--room-port 60002] [--log mp_udp.jsonl] [--lan]
                                                     [--no-init-ack]   (pure recorder, never replies)
"""
from __future__ import annotations

import argparse
import ipaddress
import json
from pathlib import Path
import select
import socket
import struct
import time

STATE_TYPES = {0x03, 0x04, 0x05, 0x06, 0x07, 0x13, 0x1d, 0x3a, 0x3c}   # replayed to newcomers (latest per type)
SERVER_ONLY = {0x0f, 0x19, 0x24, 0x27, 0x2b, 0x2e, 0x30, 0x3b}  # requests to the server, never relayed (0x0f: sent ~1/s after finishing; relayed it showed "All opponents have left", run 47)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=60000)
    ap.add_argument("--game-port", type=int, default=60001)
    ap.add_argument("--room-port", type=int, default=60002)
    ap.add_argument("--log", default="mp_udp.jsonl")
    ap.add_argument("--track", type=int, default=55, help="room track id (Tracks/data/<name>-<id>)")
    ap.add_argument("--laps", type=int, default=1)
    ap.add_argument("--min-players", type=int, default=2, help="start the race when this many are in the room")
    ap.add_argument("--start-delay", type=float, default=8.0, help="seconds after the last join before starting")
    ap.add_argument("--single-port-loopback", action="store_true",
                    help="EXPERIMENTAL, broken (run 47): send loopback peers to port 60000 for every role; the client"
                         " then reuses its master connection for game messages and nothing answers them")
    ap.add_argument("--countdown-ms", type=int, default=5000, help="race start = all ready + this many ms")
    ap.add_argument("--no-init-ack", dest="init_ack", action="store_false", help="never reply (pure recorder)")
    ap.add_argument("--no-warm", dest="warm", action="store_false",
                    help="do not warm up / keep alive the emulator's flows (loopback peers)")
    ap.add_argument("--lan", action="store_true",
                    help="listen on all interfaces, but accept only loopback and private home-network senders")
    a = ap.parse_args()
    if a.lan:
        a.bind = "0.0.0.0"
    socks = {}
    for name, port in (("master", a.port), ("game", a.game_port), ("room", a.room_port)):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.bind((a.bind, port))
        socks[s] = name
    mode = "server" if a.init_ack else "records only, never replies"
    print(f"RETR0 mp on {a.bind}: master {a.port}, game {a.game_port}, room {a.room_port} ({mode}); log -> {a.log}",
          flush=True)

    out_seq: dict = {}       # (socket name, peer) -> our next Data sequence
    token: dict = {}         # (socket name, peer) -> the client's connection token
    room: list = []          # peers in the room (room socket)
    state: dict = {}         # peer -> {type: last message}

    def my_address_for(peer) -> str:
        if ipaddress.ip_address(peer[0]).is_loopback:
            return "10.0.2.2"                                 # the emulator's alias for this PC
        t = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            t.connect(peer)
            return t.getsockname()[0]
        finally:
            t.close()

    def addr_bytes(ip: str, port: int) -> bytes:
        return struct.pack("<IH", struct.unpack(">I", socket.inet_aton(ip))[0], port)

    with open(a.log, "a", encoding="utf-8") as log:
        def record(direction: str, peer, pkt: bytes) -> None:
            rec = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "t": round(time.time() % 1000, 3), "dir": direction,
                   "peer": f"{peer[0]}:{peer[1]}", "len": len(pkt), "hex": pkt.hex()}
            log.write(json.dumps(rec) + "\n"); log.flush()
            print(f"{rec['time']} {direction:4} {rec['peer']} {len(pkt):5}  {pkt[:32].hex()}", flush=True)

        # Single-port mode for the emulator (run 47): the client reuses one local port (60002) for the master, game
        # and room connections, and the emulator's NAT sometimes drops the first packet to a NEW destination port
        # right after the previous connection closes ("Unable to connect to game server"; test packets from fresh
        # ports always arrived). Loopback peers (= the emulator) are therefore sent to port 60000 for all three
        # roles, and each connection's role is told apart by its fmRUDP token.
        master_sock = next(s for s, n in socks.items() if n == "master")
        conn_role: dict = {}      # (peer, token) -> "master" / "game" / "room" (single-port peers)
        phase: dict = {}          # peer -> role the next new connection gets

        def single(peer) -> bool:
            return a.single_port_loopback and ipaddress.ip_address(peer[0]).is_loopback

        # Retransmission (run 57). Our Data packets ask for an ack (flags bit 2) and the client delivers them IN
        # ORDER: it acks later packets but holds them until the missing one arrives. The server never re-sent, so
        # one packet lost on Wi-Fi froze every later message on that device for the rest of the race. Race
        # 2026-12-04 14:51: room seq 62 to the K1 was never acked; the K1 then logged no "recv" at all (no
        # PENALISED, no GAME_PLAYER_FINISHED_RACE), drew the emulator's car in the wrong place (both showed 1st)
        # and waited for opponents forever. Unacked packets are now re-sent until acked.
        # Two channels, each with its own sequence (race traffic 2026-12-04): flags 7 = reliable, in order, acked
        # (lobby/race events); flags 3 = unreliable, never acked - the clients send every 0x0c POS_UPDATE this way
        # (985 of 985 from the K1, sequence 0, 1, 2 ... apart from the flags-7 sequence). The server used to relay
        # positions on the reliable channel, so a lost position blocked everything behind it; they now go out
        # the way the clients send them.
        unacked: dict = {}        # (socket name, peer) -> {seq: [packet, last send time, sends]}
        out_seq_u: dict = {}      # (socket name, peer) -> next unreliable (flags 3) sequence
        RESEND_S, RESEND_MAX = 0.3, 30

        def send_data(s, peer, payload: bytes, reliable: bool = True) -> None:
            name = socks[s]
            k = (name, peer)
            if k not in token:
                return
            seqs = out_seq if reliable else out_seq_u
            seq = seqs.get(k, 0); seqs[k] = seq + 1
            pkt = b"\x03" + token[k] + (b"\x07" if reliable else b"\x03") + struct.pack("<I", seq) + payload
            send_raw(master_sock if single(peer) else s, pkt, peer)
            if reliable:
                unacked.setdefault(k, {})[seq] = [pkt, time.time(), 1]
            record(name[0] + "out", peer, pkt)

        def send_raw(s, pkt: bytes, peer) -> None:
            try:
                s.sendto(pkt, peer)
            except OSError as e:                      # e.g. the emulator's NAT mapping is gone
                print(f"send to {peer[0]}:{peer[1]} failed: {e}", flush=True)

        def resend_due() -> None:
            now = time.time()
            for k, q in list(unacked.items()):
                for seq, e in list(q.items()):
                    if now - e[1] < RESEND_S:
                        continue
                    if e[2] >= RESEND_MAX:
                        del q[seq]
                        record("note", k[1], f"{k[0]} seq {seq}: no ack after {RESEND_MAX} sends, dropped".encode())
                        continue
                    s = master_sock if single(k[1]) else next(x for x, n in socks.items() if n == k[0])
                    send_raw(s, e[0], k[1]); e[1] = now; e[2] += 1
                    record(k[0][0] + "rs", k[1], e[0])   # "rs" = re-sent

        # Emulator connect warm-up (run 57). Packets from the emulator reach this PC from 127.0.0.1 through its NAT;
        # Windows drops the FIRST datagram of each new flow (NAT port -> one of our ports) unless this server has
        # sent on that flow first. The game sends each Init once with a 5 s timeout, so a GO needed 2-4 tries
        # ("Unable to connect to game server": master, then game, then room failed in turn). Test 2026-12-04
        # (gamesim, fresh sender each run): without warm-up the game and room packets were lost every time; with
        # it they arrived. So: on the first packet from a loopback peer, every socket sends it a stray DataAck, and
        # every WARM_EVERY s all three flows are refreshed - that also keeps the emulator's NAT mapping (and so its
        # port) alive between races. The DataAck names a sequence never sent, which the client ignores like any
        # duplicate ack. Peers are kept in mp_warm_peers.json so a server restart warms them again at once.
        WARM_EVERY, WARM_FOR = 15.0, 4 * 3600.0
        warm_file = Path(a.log).with_name("mp_warm_peers.json")
        try:
            warm_peers = {tuple((p.rsplit(":", 1)[0], int(p.rsplit(":", 1)[1]))): t
                          for p, t in json.loads(warm_file.read_text()).items() if time.time() - t < WARM_FOR}
        except (OSError, ValueError):
            warm_peers = {}
        last_warm = [0.0]

        def warm(peer) -> None:
            for s, name in socks.items():
                send_raw(s, b"\x04" + token.get((name, peer), b"\0\0\0\0") + b"\xff\xff\xff\xff", peer)

        def note_peer(peer) -> None:
            if not (a.warm and ipaddress.ip_address(peer[0]).is_loopback):
                return
            new = peer not in warm_peers
            warm_peers[peer] = time.time()
            if new:
                warm(peer)
                record("note", peer, b"warm-up: new loopback peer")
                try:
                    warm_file.write_text(json.dumps({f"{p[0]}:{p[1]}": t for p, t in warm_peers.items()}))
                except OSError:
                    pass

        def warm_all() -> None:
            now = time.time()
            if not a.warm or now - last_warm[0] < WARM_EVERY:
                return
            last_warm[0] = now
            for p, t in list(warm_peers.items()):
                if now - t < WARM_FOR:
                    warm(p)
                else:
                    del warm_peers[p]

        room_sock = next(s for s, n in socks.items() if n == "room")

        # Client clocks (run 47): the race times in 0x0a READY (u64 at 1) and 0x0c POS_UPDATE (u64, last 8 bytes) are
        # each device's own wall clock in epoch ms - the fmRUDP ClockSync offset does not apply to them. Measured:
        # emulator -1.05 s, K1 -4.2 s from the PC, so one shared start time and raw relayed stamps put the cars
        # seconds apart. The 32-bit client also sends only the low 32 bits (high half 0). So the server keeps
        # each client's offset (median of recent stamp - receive time, modulo 2^32) and translates every relayed
        # stamp, and the 0x3d start time, into the receiver's clock as a full u64.
        clock_samples: dict = {}  # peer -> recent (stamp - server ms) samples, signed 32-bit

        def now_ms() -> int:
            return int(time.time() * 1000)

        narrow: set = set()       # peers whose stamps have a zero high half (32-bit client, e.g. the K1)

        def note_stamp(peer, stamp: int) -> None:
            if stamp >> 32 == 0:
                narrow.add(peer)
            d = (stamp - now_ms()) & 0xffffffff
            d = d - (1 << 32) if d >= 1 << 31 else d
            v = clock_samples.setdefault(peer, [])
            v.append(d)
            del v[:-41]

        def offset(peer) -> int:
            v = sorted(clock_samples.get(peer, [0]))
            return v[len(v) // 2]

        def translate(stamp: int, src, to) -> int:
            """A stamp on src's clock (full or low-32 only) -> the same moment on to's clock, full u64."""
            ref = now_ms() + offset(src)
            age = (stamp - ref) & 0xffffffff
            age = age - (1 << 32) if age >= 1 << 31 else age
            out = now_ms() + offset(to) + age
            # A 32-bit client gets its own format back (high half 0): with full u64 stamps the K1 drew the
            # emulator's car 400 yd ahead while the emulator showed both side by side (run 47).
            return out & 0xffffffff if to in narrow else out

        def forward(src, msg: bytes, to) -> None:
            if msg[:1] == b"\x0c" and len(msg) >= 9:
                msg = msg[:-8] + struct.pack("<Q", translate(struct.unpack_from("<Q", msg, len(msg) - 8)[0], src, to))
            elif msg[:1] == b"\x0a" and len(msg) >= 9:
                msg = msg[:1] + struct.pack("<Q", translate(struct.unpack_from("<Q", msg, 1)[0], src, to)) + msg[9:]
            send_data(room_sock, to, b"\x37" + addr_bytes(src[0], src[1]) + msg, reliable=msg[:1] != b"\x0c")

        def player_name(p) -> str:
            """The name a room member sent in 0x13 SET_PLAYER_NAME (u8 length + text), '' if none yet."""
            m = state.get(p, {}).get(0x13, b"")
            return m[2:2 + m[1]].decode("utf-8", "replace") if len(m) >= 2 else ""

        def lobby_settings(to) -> bytes:
            """0x06 LOBBY_SETTINGS, online parser 0xbacd80 (run 47): u32 flags, u32 receiver's own slot, u8 track
            count, u8 slot count, [bit0 u16 track] [bit1 u8 laps] [bit3 u16], then per slot: u8 present; if present
            [bit4 u8-len name], u8 (+0x88), address (u32+u16), u8 (+0x1c4), [bit5 u32 car] [bit6 u32] [bit7 u8 ready]
            [bit8 u8] [bit22 u32] [bit23 3*u8+4*u32]; then [bit16 u8 n + n*u8] [bit19 u8,u8] [bit20 u32]."""
            # Writer 0xbac734: u8 #1 = connected-player count (+0x128), u8 #2 = slot count (0x13e8a30); run 47 first
            # sent 1 for the player count and both lobbies went blank. Track/laps (bits 0/1) left out for now.
            # bit16: player -> slot index list (0x12e99a8/99c8, read by 0x12e6828); without it both players resolve
            # to the same slot and the matchmaking list marks them "ERROR" (duplicate check 0x1502d14).
            # The game uses the dedicated-server parser 0xbad530 (match +0x118 == 6, not 1): same per-slot layout, plus
            # bit9 = u32 member id -> +0x290. The matchmaking list marks two players with the same +0x290 "ERROR"
            # (0x1502d14); offline every member id is 0, so RETR0 sends 1, 2, ... per slot.
            flags = (1 << 4) | (1 << 5) | (1 << 7) | (1 << 9) | (1 << 16)   # name, car, ready, member id, order
            out = b"\x06" + struct.pack("<IIBB", flags, room.index(to), len(room), len(room))
            for i, p in enumerate(room):
                st = state.get(p, {})
                name = st.get(0x13, b"\x13\x06Player")[2:2 + st.get(0x13, b"\x13\x06")[1]]
                car = struct.unpack_from("<I", st[0x04], 1)[0] if len(st.get(0x04, b"")) >= 5 else 0
                # u8 +0x88: 1 shows the player as "ERROR" in the lobby list (run 47), so 0; +0x1c4 = connection state,
                # 1 = connected (ready check 0x12eccb4 is +0x1c4 == 1 && +0x89 != 0); sending the slot index there
                # made slot 0 show "WAITING...".
                out += b"\x01" + bytes([len(name)]) + name + b"\x00" + addr_bytes(p[0], p[1]) + b"\x01"
                out += struct.pack("<IBI", car, 1, i + 1)  # bit5 car, bit7 ready (+0x89), bit9 member id (+0x290)
            out += bytes([len(room)]) + bytes(range(len(room)))   # bit16
            return out

        def send_settings() -> None:
            for p in room:
                send_data(room_sock, p, lobby_settings(p))

        start_at = [0.0]          # time to send LOBBY_START_RACE (0 = not scheduled)
        in_intro: set = set()     # room members that sent FINISHED_INTRO
        countdown_sent = [False]  # 0x3d already sent for this race
        room_opened = [0.0]       # when the current lobby got its first player (mp_room.json)
        finish_msgs: dict = {}    # peer -> its 0x0e GAME_PLAYER_FINISHED_RACE in the current race

        def start_race() -> None:
            """0x08 LOBBY_START_RACE (case 0xbb027c): same body as LOBBY_SETTINGS (parsed by 0xbacd04), then the
            client's lobby listeners (vt+0x20) start the race."""
            # 0x3e GRID_POSITION (case 0xbb03f0): finds the player by the sender address (0x12e8428) and stores an
            # i8 at player +0xac. Clients never send it, so without it every car got the same slot and the second
            # car started under/beside the track (run 47). Sent wrapped in 0x37 so each one names its player,
            # including the receiver itself. Slot = room order, 1-based: with 0-based slots the car given 0 still
            # started under the track while the one given 1 started on the grid (run 47). PROVISIONAL.
            for to in room:
                for i, p in enumerate(room):
                    forward(p, b"\x3e" + bytes([i + 1]), to)
            countdown_sent[0] = False
            in_intro.clear()
            finish_msgs.clear()
            for p in room:
                send_data(room_sock, p, b"\x08" + lobby_settings(p)[1:])
            record("note", ("0.0.0.0", 0), f"start race, {len(room)} players".encode())

        while True:
            ready, _, _ = select.select(list(socks), [], [], 0.1)
            resend_due()
            warm_all()
            if start_at[0] and time.time() >= start_at[0]:
                start_at[0] = 0.0
                if len(room) >= a.min_players:
                    start_race()
            for s in ready:
                try:
                    pkt, peer = s.recvfrom(65535)
                except ConnectionResetError:
                    continue      # Windows: an ICMP "port unreachable" from an earlier send (e.g. a closed NAT port)
                ip = ipaddress.ip_address(peer[0])
                if not (ip.is_loopback or ip.is_private or ip.is_link_local):
                    continue                                  # home network only
                note_peer(peer)
                name = socks[s]
                if s is master_sock and single(peer) and pkt:
                    if len(pkt) == 9 and pkt[0] == 0:
                        conn_role[(peer, pkt[5:9])] = phase.get(peer, "master")
                    tok = pkt[5:9] if pkt[0] in (0, 2) and len(pkt) == 9 else pkt[1:5]
                    name = conn_role.get((peer, tok), "master")
                    if pkt[0] == 3 and len(pkt) > 10 and pkt[10] == 0x19 and name != "master":
                        # a new GO: the master hello always comes first, whatever the phase said
                        token[("master", peer)] = token.pop((name, peer), tok)
                        out_seq[("master", peer)] = out_seq.pop((name, peer), 0)
                        name = conn_role[(peer, tok)] = "master"
                    s = next(x for x, n in socks.items() if n == name)   # logical socket for this role
                record(name[0] + "in", peer, pkt)
                if not a.init_ack or not pkt:
                    continue
                k = (name, peer)
                if len(pkt) == 9 and pkt[0] == 0:             # Init -> InitAck; new connection
                    token[k] = pkt[5:9]; out_seq[k] = 0; out_seq_u[k] = 0; unacked.pop(k, None)
                    r = b"\x01" + pkt[5:9]; (master_sock if single(peer) else s).sendto(r, peer); record(name[0] + "out", peer, r)
                    continue
                if len(pkt) == 1 and pkt[0] == 7:
                    # ClockSync (1 byte) -> ClockSyncAck (u8 8, u64 server time). Client 0x146a344:
                    # offset = now - server_time - rtt/2, and its network clock (0x1464470, used by the 0x0a READY
                    # time, 0x3d countdown and 0x0c position stamps) becomes now - offset = server epoch ms. Without
                    # it each device raced on its own wall clock (run 47: start, timer and positions out of sync).
                    r = b"\x08" + struct.pack("<Q", int(time.time() * 1000)); (master_sock if single(peer) else s).sendto(r, peer)
                    record(name[0] + "out", peer, r)
                    continue
                if pkt[0] == 2:                               # Abort: connection closed by the client
                    # u8 2, u32 reason, u32 token. The client answers a packet for a connection it does not have
                    # (e.g. our warm-up ack) with Abort reason 3, token 0 (run 57): only an Abort naming the open
                    # connection's token closes it.
                    if len(pkt) >= 9 and k in token and pkt[5:9] != token[k]:
                        continue
                    token.pop(k, None); unacked.pop(k, None)
                    if name == "room" and peer in room:
                        room.remove(peer)
                        for other in room:                    # GAME_PLAYER_DISCONNECTED (provisional)
                            forward(peer, b"\x23", other)
                        send_settings()
                    continue
                if pkt[0] == 4 and len(pkt) >= 9:             # DataAck: u8 4, u32 token, u32 our sequence
                    unacked.get(k, {}).pop(struct.unpack_from("<I", pkt, 5)[0], None)
                    continue
                if len(pkt) < 10 or pkt[0] != 3:
                    continue
                token.setdefault(k, pkt[1:5])
                if pkt[5] & 4:                                # DataAck
                    r = b"\x04" + pkt[1:5] + pkt[6:10]; (master_sock if single(peer) else s).sendto(r, peer); record(name[0] + "out", peer, r)
                msg = pkt[10:]
                if not msg:
                    continue                                  # keep-alive
                typ = msg[0]
                if typ in STATE_TYPES:
                    state.setdefault(peer, {})[typ] = msg
                if name == "master" and typ == 0x19:          # REQUEST_SERVER_LIST -> GAME_SERVER_LIST
                    host = my_address_for(peer).encode()
                    send_data(s, peer, b"\x1a" + bytes([len(host)]) + host
                              + struct.pack("<H", a.port if single(peer) else a.game_port))
                    phase[peer] = "game"
                elif typ in (0x24, 0x27, 0x2e) and name == "game":   # join -> ROOM_FOUND (the room socket)
                    send_data(s, peer, b"\x17" + addr_bytes(my_address_for(peer),
                                                            a.port if single(peer) else a.room_port))
                    phase[peer] = "room"
                elif typ in (0x24, 0x27, 0x2e) and name == "room":   # joined the room
                    if peer not in room:
                        for other in room:                    # members' state -> newcomer, newcomer's -> members
                            for m in state.get(other, {}).values():
                                forward(other, m, peer)
                            for m in state.get(peer, {}).values():
                                forward(peer, m, other)
                        if not room:  # lobby opened: the sync service picks the race track as of this moment (run 47)
                            room_opened[0] = time.time()
                        room.append(peer)
                        # Run 48: "members" = each slot's device address (member id = slot + 1, as sent in
                        # LOBBY_SETTINGS), so the sync service can tie race results to its players for ratings.
                        try:
                            Path(a.log).with_name("mp_room.json").write_text(json.dumps({
                                "opened": room_opened[0],
                                "members": [{"id": i + 1, "address": p[0],
                                             "name": player_name(p)} for i, p in enumerate(room)]}))
                        except OSError:
                            pass
                    send_settings()
                    if len(room) >= a.min_players:
                        start_at[0] = time.time() + a.start_delay   # start once the lobby has been shown
                elif typ == 0x3b:                             # player count (layout PROVISIONAL)
                    send_data(s, peer, b"\x3b" + msg[1:6] + struct.pack("<I", max(len(room), 1)))
                elif name == "room" and typ not in SERVER_ONLY and peer in room:
                    if typ == 0x0C and len(msg) >= 9:
                        note_stamp(peer, struct.unpack_from("<Q", msg, len(msg) - 8)[0])
                    elif typ == 0x0A and len(msg) >= 9:
                        # 0x0a carries the device clock + ~5000 ms (a proposed launch time), not "now": measured
                        # +5031 / +4998 against the 0x0c offsets (run 47). Used only until 0x0c samples arrive.
                        if not clock_samples.get(peer):
                            note_stamp(peer, struct.unpack_from("<Q", msg, 1)[0] - 5000)
                    for other in room:
                        if other != peer:
                            forward(peer, msg, other)
                    if typ == 0x0E:
                        # GAME_PLAYER_FINISHED_RACE: also echoed to the sender (wrapped as from itself, like 0x3e).
                        # Run 47: relayed only to the others, every device showed the opponent's time but itself
                        # as DNF on the results screen. PROVISIONAL.
                        forward(peer, msg, peer)
                        # Run 48: the K1 stayed on "Waiting for Opponents" after a race; the emulator's 0x0e had
                        # reached it ~2 s BEFORE its own finish, and the wait check 0x12ea148 needs every player's
                        # finished flag (+0x7c, set by case 0xbaff50). So each finisher also gets the earlier
                        # finishers' 0x0e again, after its own finish. PROVISIONAL.
                        for other, m in finish_msgs.items():
                            if other != peer and other in room:
                                forward(other, m, peer)
                        finish_msgs[peer] = msg
                    if typ == 0x0A:
                        # FINISHED_INTRO (u64 client time). Run 47: clients wait here after the intro; once every
                        # member has sent it, the server sends 0x42 ALL_PLAYERS_IN_INTRO (no body; case 0xbb0500
                        # calls the race listeners vt+0x38). PROVISIONAL.
                        in_intro.add(peer)
                        if all(p in in_intro for p in room) and not countdown_sent[0]:
                            countdown_sent[0] = True          # clients send 0x0a twice; one start time per race
                            # 0x0a is "READY TO PLAY" (0xbac00c; u64 = client clock, epoch ms - the 32-bit client
                            # sends only the low 32 bits). Then: 0x42 ALL_PLAYERS_IN_INTRO and 0x3d SET_COUNTDOWN
                            # (case 0xbb04b4: u8 on, u64 start time on the same clock; GameMode 0xf20548 shows
                            # "RACE STARTS IN" from it). PROVISIONAL: start = server now + 5 s.
                            start = now_ms() + a.countdown_ms
                            for p in room:                    # same moment, expressed on each client's own clock
                                send_data(room_sock, p, b"\x42")
                                send_data(room_sock, p, b"\x3d\x01" + struct.pack("<Q", start + offset(p)))
                            record("note", ("0.0.0.0", 0), (f"all ready, countdown to {start}, offsets "
                                   + ", ".join(f"{p[0]}:{offset(p)}" for p in room)).encode())
                            in_intro.clear()
                    if typ in (0x04, 0x13):                   # name or car changed: refresh everyone's lobby
                        send_settings()


if __name__ == "__main__":
    main()
