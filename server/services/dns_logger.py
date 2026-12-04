"""Project RETR0 - discovery DNS server for the test emulator. Logs every hostname looked up; resolves NOTHING.

Every query is answered NXDOMAIN ("no such host"), so no lookup ever reaches a real DNS server and the game
never learns an address: nothing can contact EA or anyone else. It only records which names the client asks for
(from Java, native or translated ARM code alike, because Android resolves all of them through netd).

Run on the host, then start the emulator with  -dns-server 127.0.0.1  and lock it with
avd_network_lock.sh lock --allow-dns  (lets DNS reach the emulator's resolver 10.0.2.3, which forwards here).

Exception (run 47): names given with --map NAME=IPv4 are answered with that address (A) and with no records for
other types (AAAA etc.), so the client falls back to IPv4. Only for pointing the game's own online-multiplayer
master-server names at a RETR0 server on this PC (e.g. 0037-mp6.cloudcell.com=10.0.2.2, the emulator's address
for the host); every other name is still NXDOMAIN.

Usage: python -I 08_TESTING/runtime/dns_logger.py [--bind 127.0.0.1] [--port 53] [--log dns_queries.jsonl]
                                                  [--map NAME=IPv4 ...]
Output: one JSON line per query {time, client, name, type[, answer]}; a summary of distinct names on Ctrl+C.
"""
from __future__ import annotations

import argparse
import json
import socket
import struct
import time
from collections import Counter

QTYPES = {1: "A", 28: "AAAA", 5: "CNAME", 12: "PTR", 15: "MX", 16: "TXT", 33: "SRV", 65: "HTTPS", 64: "SVCB"}


def parse_question(pkt: bytes) -> tuple[str, int, int]:
    """Return (name, qtype, end offset of the question) for the first question. Raises on malformed input."""
    o, labels = 12, []
    while True:
        n = pkt[o]
        if n == 0:
            o += 1
            break
        if n & 0xC0:
            raise ValueError("compression pointer in question")
        labels.append(pkt[o + 1:o + 1 + n].decode("ascii", "replace"))
        o += 1 + n
        if o > len(pkt) or len(labels) > 64:
            raise ValueError("bad name")
    qtype, _qclass = struct.unpack_from(">HH", pkt, o)
    return ".".join(labels).lower(), qtype, o + 4


def nxdomain(pkt: bytes, q_end: int) -> bytes:
    tid, flags = struct.unpack_from(">HH", pkt, 0)
    rd = flags & 0x0100
    # QR=1, opcode copied, RD copied, RA=1, RCODE=3 (NXDOMAIN); one question, no answers
    out_flags = 0x8000 | (flags & 0x7800) | rd | 0x0080 | 3
    return struct.pack(">HHHHHH", tid, out_flags, 1, 0, 0, 0) + pkt[12:q_end]


def answer(pkt: bytes, q_end: int, qtype: int, ip: str) -> bytes:
    """NOERROR reply: one A record (TTL 60) for an A query, no records (NODATA) for any other type."""
    tid, flags = struct.unpack_from(">HH", pkt, 0)
    out_flags = 0x8000 | (flags & 0x7800) | (flags & 0x0100) | 0x0080 | 0x0400   # QR, RD copied, RA, AA
    if qtype != 1:
        return struct.pack(">HHHHHH", tid, out_flags, 1, 0, 0, 0) + pkt[12:q_end]
    rr = struct.pack(">HHHIH", 0xC00C, 1, 1, 60, 4) + socket.inet_aton(ip)          # name = pointer to question
    return struct.pack(">HHHHHH", tid, out_flags, 1, 1, 0, 0) + pkt[12:q_end] + rr


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=53)
    ap.add_argument("--log", default="dns_queries.jsonl")
    ap.add_argument("--map", action="append", default=[], metavar="NAME=IPv4",
                    help="answer this name with this IPv4 address (repeatable); everything else stays NXDOMAIN")
    a = ap.parse_args()
    mapped: dict[str, str] = {}
    for m in a.map:
        n, _, ip = m.partition("=")
        socket.inet_aton(ip)                     # rejects anything that is not an IPv4 address
        mapped[n.strip().lower().rstrip(".")] = ip.strip()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind((a.bind, a.port))
    seen: Counter[str] = Counter()
    print(f"dns_logger listening on {a.bind}:{a.port} (NXDOMAIN except {len(mapped)} mapped names); log -> {a.log}",
          flush=True)
    with open(a.log, "a", encoding="utf-8") as log:
        try:
            while True:
                pkt, addr = s.recvfrom(4096)
                try:
                    name, qtype, q_end = parse_question(pkt)
                except (ValueError, IndexError, struct.error):
                    continue
                t = QTYPES.get(qtype, str(qtype))
                rec = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "client": addr[0], "name": name, "type": t}
                ip = mapped.get(name)
                if ip:
                    rec["answer"] = ip if qtype == 1 else "nodata"
                log.write(json.dumps(rec) + "\n"); log.flush()
                if seen[name] == 0:
                    print(f"NEW  {t:5} {name}" + (f" -> {ip}" if ip else ""), flush=True)
                seen[name] += 1
                s.sendto(answer(pkt, q_end, qtype, ip) if ip else nxdomain(pkt, q_end), addr)
        except KeyboardInterrupt:
            pass
    print("\nDistinct names:", flush=True)
    for n, c in seen.most_common():
        print(f"{c:6}  {n}")


if __name__ == "__main__":
    main()
