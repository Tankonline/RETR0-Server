"""Tests for the RETR0 local service and the request/auth parsers it relies on.

These check internal consistency against the documented formats (NETWORKING_ANALYSIS §8.21). They do not
prove the real client accepts the replies: that needs the approved runtime test.
"""
import struct
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "services" / "cloudcell_codec"))
sys.path.insert(0, str(ROOT / "server" / "services" / "local_service"))
import cloudcell_codec as cc  # noqa: E402
import retr0_local_service as svc  # noqa: E402


def _auth_body(state=1, member=0, identity="device-abc"):
    return cc.build_auth_request(state, member, ids=(7, 8, 9),
                                 strings=(identity, "a", "b", "c", "d", "e", "f"),
                                 identities=[(0, ["prov", "uid", "secret-token", "name"])], flag=0)


def _read_auth_reply(body):
    ok, value, state, member, dev, ua, ub, fc = struct.unpack_from("<8I", body)
    (n,) = struct.unpack_from("<I", body, 32)
    token = body[36:36 + n].decode()
    (timeout,) = struct.unpack_from("<I", body, 36 + n)
    assert 40 + n == len(body)
    return ok, state, member, dev, token, timeout


def test_sync_request_roundtrip():
    subs = [cc.pack_subsync(*cc.SUBSYNC_SERVER_VARIABLES, b"\x05\x00\x00\x00")]
    body = cc.build_sync_request([(10712, 4373, b"\x05\x00\x00\x00"), (47, 7277, b"\x01\x00\x00\x00")],
                                 member_id=1000001, token="tok", s0="x",
                                 tags=[(0, "a"), (1, "b"), (3, "c"), (6, "d"), (4, "e"), (5, "f")])
    req = cc.parse_sync_request(body)
    assert req["member_id"] == 1000001 and req["token"] == "tok" and req["auth_kind"] == 3
    assert [(t, p) for t, p, _ in req["subsyncs"]] == [(10712, 4373), (47, 7277)]
    assert [k for k, _ in req["tags"]] == [0, 1, 3, 6, 4, 5]
    assert subs  # helper consistency


def test_auth_request_roundtrip_and_strictness():
    body = _auth_body()
    req = cc.parse_auth_request(body)
    assert req["state"] == 1 and req["member_id"] == 0 and len(req["strings"]) == 7
    with pytest.raises(ValueError):
        cc.parse_auth_request(body + b"\x00")          # must consume the whole body
    with pytest.raises(ValueError):
        cc.parse_sync_request(body)                    # an auth body is not a sync body


def test_auth_success_reply_layout():
    r = cc.auth_success_reply(1000001, "abcd", 3600, value=42)
    ok, state, member, dev, token, timeout = _read_auth_reply(r)
    assert (ok, state, member, dev, token, timeout) == (1, 2, 1000001, 0, "abcd", 3600)
    assert cc.auth_failure_reply() == b"\x00\x00\x00\x00"


@pytest.fixture
def service(tmp_path):
    store = svc.Store(tmp_path / "data")
    return svc.Service(store, "http://127.0.0.1:8780")


def test_auth_issues_stable_member_and_fresh_tokens(service):
    r1 = _read_auth_reply(cc.unwrap(service.handle_post(cc.wrap_request(_auth_body()))))
    r2 = _read_auth_reply(cc.unwrap(service.handle_post(cc.wrap_request(_auth_body(state=4, member=r1[2])))))
    other = _read_auth_reply(cc.unwrap(service.handle_post(cc.wrap_request(_auth_body(identity="other")))))
    assert r1[0] == 1 and r1[1] == 2
    assert r1[2] == r2[2] != other[2]
    assert r1[4] != r2[4]


def test_identity_strings_are_not_stored(service, tmp_path):
    service.handle_post(cc.wrap_request(_auth_body(identity="device-abc")))
    state_text = (tmp_path / "data" / "state.json").read_text()
    for secret in ("device-abc", "secret-token", "uid"):
        assert secret not in state_text


def test_sync_reply_has_one_part_per_subsync_in_order(service):
    auth = _read_auth_reply(cc.unwrap(service.handle_post(cc.wrap_request(_auth_body()))))
    service.store.state["server_variables"] = {"RRTV_Enabled": "0"}
    body = cc.build_sync_request([(10712, 4373, b"\x05\x00\x00\x00"),
                                  (12345, 1, b"unknown"),
                                  (10660, 5638, cc.gsm_upload_request(1, "a", "b"))],
                                 member_id=auth[2], token=auth[4])
    reply = cc.unwrap(service.handle_post(cc.wrap_request(body)))
    ok, value = struct.unpack_from("<II", reply)
    assert ok == 1
    member, dev, device, u_b, flag = struct.unpack_from("<IIIII", reply, 8)   # LegacyManager header
    assert member == auth[2] and (dev, device, u_b, flag) == (0, 0, 0, 0)
    off, parts = 28, []
    for _ in range(3):
        (n,) = struct.unpack_from("<I", reply, off)
        parts.append(reply[off + 4: off + 4 + n])
        off += 4 + n
    assert off == len(reply)
    assert cc.parse_server_variables_response(parts[0]) == [("RRTV_Enabled", "0")]
    assert parts[1] == b""                                   # no handler -> empty part
    status, = struct.unpack_from("<I", parts[2])
    assert status == 0 and b"http://127.0.0.1:8780/retr0/cloudsave/" in parts[2]


def test_garbage_is_rejected(service):
    with pytest.raises(ValueError):
        service.handle_post(cc.wrap_request(b"\x01\x02\x03\x04"))


def test_cloudsave_paths_cannot_escape(service):
    for member, key in (("..", "x"), ("1", "../x"), ("1", "a/b"), ("x1", "k")):
        with pytest.raises(ValueError):
            service.store.cloudsave_path(member, key)


def test_https_with_self_signed_certificate(tmp_path):
    """The client syncs over HTTPS; check the service serves it with a locally generated certificate.
    Needs the openssl command line tool (shipped with Git for Windows); fails loudly if it is missing."""
    import http.client
    import shutil
    import ssl
    import subprocess
    openssl = shutil.which("openssl")
    assert openssl, "openssl CLI not found on PATH (needed to generate a test certificate)"
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=retr0-local-test", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", str(key), "-out", str(cert)],
                   check=True, capture_output=True)
    httpd = svc.serve("127.0.0.1", 0, str(tmp_path / "data"), str(cert), str(key))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    # Verify against the generated certificate (the game itself would accept any certificate, K-16).
    ctx = ssl.create_default_context(cafile=str(cert))
    conn = http.client.HTTPSConnection("127.0.0.1", httpd.server_address[1], timeout=10, context=ctx)
    try:
        conn.request("POST", "/CC_Sync.php", body=cc.wrap_request(_auth_body()))
        r = conn.getresponse()
        assert r.status == 200
        assert _read_auth_reply(cc.unwrap(r.read()))[1] == 2
    finally:
        conn.close()
        httpd.shutdown()
        httpd.server_close()


def test_http_end_to_end(tmp_path):
    """Over real loopback HTTP, with a keep-alive client (as Android's HttpURLConnection behaves)."""
    import http.client
    httpd = svc.serve("127.0.0.1", 0, str(tmp_path / "data"))
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    port = httpd.server_address[1]
    base = f"http://127.0.0.1:{port}"
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        def call(method, path, body=None):
            conn.request(method, path, body=body)
            r = conn.getresponse()
            return r.status, r.read()

        status, raw = call("POST", "/CC_Sync.php", cc.wrap_request(_auth_body()))
        assert status == 200
        auth = _read_auth_reply(cc.unwrap(raw))
        status, raw = call("POST", "/CC_Sync.php", cc.wrap_request(cc.build_sync_request(
            [(10660, 5638, cc.gsm_upload_request(1, "a", "b"))], member_id=auth[2], token=auth[4])))
        assert status == 200
        reply = cc.unwrap(raw)
        (n,) = struct.unpack_from("<I", reply, 28)          # after ok, value and the 20-byte member header
        part = reply[32:32 + n]
        (klen,) = struct.unpack_from("<I", part, 4)
        (ulen,) = struct.unpack_from("<I", part, 8 + klen)
        url = part[12 + klen: 12 + klen + ulen].decode()
        assert url.startswith(base + "/retr0/cloudsave/")
        path = url[len(base):]
        assert call("PUT", path, b"SAVE-BYTES")[0] == 200
        assert call("GET", path) == (200, b"SAVE-BYTES")
        assert call("POST", "/CC_Sync.php", b"junk")[0] == 400
    finally:
        conn.close()
        httpd.shutdown()
        httpd.server_close()


def test_file_manager_codec_roundtrip():
    req = cc.file_manager_request([("1", 5), ("12", 7)])
    assert cc.parse_file_manager_request(req) == [("1", 5), ("12", 7)]
    rep = cc.file_manager_response([(False, "12", 8, b"DATA"), (True, "dir", 1, b"")], ["old"])
    assert cc.parse_file_manager_response(rep) == ([(False, "12", 8, b"DATA"), (True, "dir", 1, b"")], ["old"])


def test_file_manager_pushes_only_changed_published_files(service):
    assert service.handlers[cc.SUBSYNC_FILE_MANAGER](1, cc.file_manager_request([("1", 3)])) == b""  # nothing published
    v12 = service.store.publish_file("12", b"catalogue-v1")
    v99 = service.store.publish_file("99", b"new-file")
    # client already has 12 at the published version, does not know 99
    rep = service.handlers[cc.SUBSYNC_FILE_MANAGER](1, cc.file_manager_request([("12", v12), ("1", 3)]))
    ups, dels = cc.parse_file_manager_response(rep)
    assert ups == [(False, "99", v99, b"new-file")] and dels == []
    # republishing bumps the version and the client gets it again
    v12b = service.store.publish_file("12", b"catalogue-v2")
    assert v12b == v12 + 1
    ups, _ = cc.parse_file_manager_response(
        service.handlers[cc.SUBSYNC_FILE_MANAGER](1, cc.file_manager_request([("12", v12), ("99", v99)])))
    assert ups == [(False, "12", v12b, b"catalogue-v2")]


def test_file_manager_rejects_unsafe_names(service):
    for bad in ("../x", "a/b", "a\\b", "", "..", "a\x08", "a:b", "\u00fc", "a b"):
        with pytest.raises(ValueError):
            service.store.publish_file(bad, b"x")


def test_publish_from_seed_copies_boxed_bytes(tmp_path):
    sys.path.insert(0, str(ROOT / "server" / "services"))
    import seed_data_decode as sd
    boxed = cc.box(cc.box(b"payload", cc.ZLIB), cc.XOR)
    seed = tmp_path / "seed.bin"
    d = b"12".decode()
    directory = struct.pack("<II", 0, 2) + d.encode() + struct.pack("<I", len(boxed))
    seed.write_bytes(sd.MAGIC + struct.pack("<I", len(directory)) + directory + boxed)
    store = svc.Store(tmp_path / "data")
    svc.publish_files(store, [], ["12"], str(seed))
    assert store.file_payload("12") == boxed and store.published_files() == {"12": 1}
    assert cc.unbox(cc.unbox(store.file_payload("12"))) == b"payload"


def test_gift_reply_uses_offerwall_kind_and_first_string(service):
    """SP-16: the client's gift listener (0xcd3cfc) switches on the second u32 (kind 2 = claimable offerwall gift,
    any value other than 0/2 is dropped) and stores only the first string. Amounts come from the catalogue."""
    meta = "type:wrench, qty:16, displayImage:store_image_coins_02.png"
    service.grant_packages = {10051: meta}
    with pytest.raises(ValueError):
        service.grant(99999, source="test")              # not an allowed currency package
    gid = service.grant(10051, source="test")
    body = service._fetch_gifts(1, b"")
    count, got_id, kind = struct.unpack_from("<III", body)
    assert (count, got_id, kind) == (1, gid, svc.OFFERWALL_GIFT_KIND) and kind == 2
    o = 12
    strings = []
    for _ in range(3):
        (n,) = struct.unpack_from("<I", body, o)
        strings.append(body[o + 4:o + 4 + n].decode())
        o += 4 + n
    assert strings == [meta, "", ""] and o == len(body)
    # acknowledged gifts (10481: u32 count, per gift u32 id, lp string, u32 flag) are not offered again
    ack = struct.pack("<II", 1, gid) + cc.lp_string(meta) + struct.pack("<I", 1)
    service._claim_gifts(1, ack)
    assert struct.unpack_from("<I", service._fetch_gifts(1, b""))[0] == 0


def test_claim_parses_the_clients_two_gift_receipt(service):
    """Byte-exact 10481 payload the client sent for gifts 4 and 5 (run 32)."""
    m1 = "type:money, qty:50000, displayImage:store_image_r_dollars_01.png"
    m2 = "type:mdollars, qty:45000, displayImage:store_image_m_dollar_02.png"
    payload = (struct.pack("<II", 2, 4) + cc.lp_string(m1) + struct.pack("<II", 1, 5) + cc.lp_string(m2)
               + struct.pack("<I", 1))
    assert len(payload) == 158
    for i in range(5):
        service.store.queue_gift(10051, "type:wrench, qty:16", "test")
    service._claim_gifts(1, payload)
    assert sorted(g["id"] for g in service.store.pending_gifts()) == [1, 2, 3]


def test_rs_and_ms_go_as_community_gifts_offered_once(service):
    """SP-17: Gold = kind 2 (claimable); R$/M$ = kind 0 (credited at once, popup title/message in strings 2/3).
    Kind 0 has no client-side duplicate check and the client asks twice per session, so it is offered once."""
    service.grant_packages = {10051: "type:wrench, qty:16", 10045: "type:money, qty:50000",
                              10461: "type:mdollars, qty:45000"}
    g_gold = service.grant(10051, source="test")
    g_rs = service.grant(10045, source="test")

    def offered(body):
        (n,), o, out = struct.unpack_from("<I", body), 4, []
        for _ in range(n):
            gid, kind = struct.unpack_from("<II", body, o); o += 8
            s = []
            for _ in range(3):
                (k,) = struct.unpack_from("<I", body, o); s.append(body[o + 4:o + 4 + k].decode()); o += 4 + k
            out.append((gid, kind, s))
        assert o == len(body)
        return out

    # SP-18: the client applies the FIRST gift's kind to the whole reply, so one reply never mixes kinds:
    # instant kind-0 gifts first, then (second request of the same session) the kind-2 gifts
    first = offered(service._fetch_gifts(1, b""))
    assert first == [(g_rs, 0, ["type:money, qty:50000", "RETR0", "Preservation grant: 50,000 R$"])]
    second = offered(service._fetch_gifts(1, b""))          # same session, before the client acknowledges
    assert second == [(g_gold, 2, ["type:wrench, qty:16", "", ""])]   # kind 0 is not offered twice


def test_custom_gifts_are_validated_community_gifts(service):
    """Operator-defined gifts: any amount within limits, or a car by id; always kind 0 with a RETR0 popup."""
    gid = service.grant_custom([("money", 12345), ("car", 383)], source="test")
    g = [x for x in service.store.pending_gifts() if x["id"] == gid][0]
    assert g["kind"] == 0 and g["metadata"] == "type:money, qty:12345;type:car, id:383"
    assert g["title"] == "RETR0" and g["message"] == "Preservation grant: 12,345 R$, car #383"
    for bad in ([("money", 0)], [("money", 10**9)], [("repair", 1)], [("car", -5)], []):
        with pytest.raises(ValueError):
            service.grant_custom(bad, source="test")


def test_driver_level_gift_is_a_validated_community_gift(service):
    """Driver level (SP-19): reward type driver_level read with lvl (0xceeaa4); 1..500; sent as a kind-0 community gift."""
    gid = service.grant_custom([("driver_level", 5)], source="test")
    g = [x for x in service.store.pending_gifts() if x["id"] == gid][0]
    assert g["kind"] == 0 and g["metadata"] == "type:driver_level, lvl:5"
    assert g["message"] == "Preservation grant: driver level 5"
    for bad in ([("driver_level", 0)], [("driver_level", 501)], [("driver_level", -1)]):
        with pytest.raises(ValueError):
            service.grant_custom(bad, source="test")


# ---- per-player gifts (run 40) ----
EMU_UA = "RealRacing3/14.0.1 [a527] Dalvik/2.1.0 (Linux; U; Android 14; sdk_gphone64_x86_64 Build/UE1A.230829.050)"
K1_UA = "RealRacing3/14.0.1 [a527] Dalvik/2.1.0 (Linux; U; Android 7.0; SHIELD Tablet K1 Build/NRD90M)"


def _sync(subs, tags=((1, "install-a"), (3, "uuid-a"))):
    return cc.wrap_request(cc.build_sync_request(list(subs), member_id=0, token="", tags=tags))


def _gift_ids(raw):
    reply = cc.unwrap(raw)
    (n,) = struct.unpack_from("<I", reply, 28)
    part = reply[32:32 + n]
    (count,) = struct.unpack_from("<I", part, 0)
    o, ids = 4, []
    for _ in range(count):
        gid, _kind = struct.unpack_from("<II", part, o); o += 8
        for _ in range(3):
            (k,) = struct.unpack_from("<I", part, o); o += 4 + k
        ids.append(gid)
    return ids


def test_device_model_from_user_agent():
    assert svc.Service.device_model(EMU_UA) == "sdk_gphone64_x86_64"
    assert svc.Service.device_model(K1_UA) == "SHIELD Tablet K1"
    assert svc.Service.device_model("curl/8") == ""


def test_players_are_told_apart_and_gifts_reach_only_their_target(service):
    fetch = [(10480, 5610, b"")]
    service.handle_post(_sync(fetch), EMU_UA, "127.0.0.1")
    service.handle_post(_sync(fetch), K1_UA, "192.168.0.50")          # same game data copied, other device
    service.handle_post(_sync(fetch, tags=((1, "install-b"), (3, "uuid-b"))), EMU_UA, "127.0.0.1")
    players = service.player_list()
    assert len(players) == 3
    k1 = next(p for p in players if p["model"] == "SHIELD Tablet K1")
    assert k1["address"] == "192.168.0.50" and k1["username"] == ""
    # learn K1's username from its racing code (10632), then gift it by name
    service.handle_post(_sync([(10632, 2369, cc.lp_string(b"NAME Speedy"))]), K1_UA, "192.168.0.50")
    assert service.store.players()[k1["key"]]["username"] == "Speedy"
    ids = service.resolve_targets(to_name="speedy")
    assert ids == [k1["key"]]
    gid = service.grant_custom([("car", 383)], source="test", target=ids[0])
    assert _gift_ids(service.handle_post(_sync(fetch), EMU_UA, "127.0.0.1")) == []          # not for the emulator
    assert _gift_ids(service.handle_post(_sync(fetch), K1_UA, "192.168.0.50")) == [gid]
    # the emulator cannot acknowledge (and so cancel) a gift meant for someone else
    assert service.store.claim_gifts({gid}, players[0]["key"] if players[0]["key"] != k1["key"] else players[1]["key"]) == []
    assert service.store.claim_gifts({gid}, k1["key"]) == [gid]


def test_gift_to_everyone_makes_one_copy_per_player(service):
    service.handle_post(_sync([]), EMU_UA, "127.0.0.1")
    service.handle_post(_sync([]), K1_UA, "192.168.0.50")
    targets = service.resolve_targets(to="all")
    assert len(targets) == 2
    ids = [service.grant_custom([("money", 1000)], source="test", target=t) for t in targets]
    assert len(set(ids)) == 2 and {g["target"] for g in service.store.pending_gifts()} == set(targets)
    with pytest.raises(ValueError):
        service.resolve_targets(to_name="nobody")
    with pytest.raises(ValueError):
        service.resolve_targets(to="not-a-key")
    assert service.resolve_targets() == [None]                          # untargeted: the old behaviour


def test_admin_players_and_cars_over_http(tmp_path):
    import http.client, json as _json
    data = tmp_path / "data"; data.mkdir()
    (data / "cars.json").write_text(_json.dumps({"cars": [{"id": 383, "name": "2019 Formula E Audi"}]}))
    httpd = svc.serve("127.0.0.1", 0, str(data))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
    try:
        def call(method, path, body=None, headers=None):
            conn.request(method, path, body=body, headers=headers or {})
            r = conn.getresponse(); return r.status, r.read()
        # the CDN proxy passes the device address in X-RETR0-Client
        assert call("POST", "/CC_Sync.php", _sync([]), {"User-Agent": K1_UA, "X-RETR0-Client": "192.168.0.77"})[0] == 200
        status, body = call("GET", "/retr0/admin/players")
        players = _json.loads(body)
        assert status == 200 and players[0]["address"] == "192.168.0.77" and players[0]["model"] == "SHIELD Tablet K1"
        assert _json.loads(call("GET", "/retr0/admin/cars")[1]) == [{"id": 383, "name": "2019 Formula E Audi"}]
        status, body = call("POST", f"/retr0/admin/gift?car=383&to={players[0]['key']}")
        assert status == 200 and _json.loads(body)["targets"] == [players[0]["key"]]
        g = svc.Store(data).pending_gifts()[0]
        assert g["target"] == players[0]["key"] and g["message"] == "Preservation grant: 2019 Formula E Audi"
        assert call("POST", "/retr0/admin/gift?car=383&to_name=ghost")[0] == 400
    finally:
        conn.close(); httpd.shutdown(); httpd.server_close()


def test_admin_sales_times_and_variables_over_http(tmp_path):
    import http.client, json as _json
    data = tmp_path / "data"; data.mkdir()
    (data / "cars.json").write_text(_json.dumps({"cars": [{"id": 383, "name": "2019 Formula E Audi"}]}))
    (data / "packs.json").write_text(_json.dumps({"packs": [
        {"id": 7, "name": "Audi Pack", "cars": [383], "a": 100, "b": 5, "c": 0},
        {"id": 8, "name": "Other Pack", "cars": [384], "a": 0, "b": 0, "c": 50}]}))
    httpd = svc.serve("127.0.0.1", 0, str(data))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
    try:
        def get(path):
            conn.request("GET", path); r = conn.getresponse(); return r.status, _json.loads(r.read())
        status, sales = get("/retr0/admin/sales")
        assert status == 200 and sales["source"] == "rotation" and len(sales["sales"]) == 2 and sales["rec_sales"] == []
        audi = [s for s in sales["sales"] if s["pack"]["id"] == 7][0]["pack"]
        assert audi["car_names"] == ["2019 Formula E Audi"] and audi["rs"] == 100 and audi["gold"] == 5
        (data / "sales.json").write_text(_json.dumps({"packs": [8]}))
        status, sales = get("/retr0/admin/sales")
        assert sales["source"] == "sales.json" and [s["pack"]["id"] for s in sales["sales"]] == [8]

        conn.request("POST", "/CC_Sync.php", body=_sync([]), headers={"User-Agent": K1_UA}); conn.getresponse().read()
        # the running server keeps its own Store in memory: record a time on disk, then restart it
        key = get("/retr0/admin/players")[1][0]["key"]
        st = svc.Store(data); st.record_time(61261, key, 19465, 383, 0.0)
        httpd.shutdown(); httpd.server_close(); conn.close()
        httpd = svc.serve("127.0.0.1", 0, str(data))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=10)
        status, times = get("/retr0/admin/times")
        assert status == 200 and times[0]["event"] == 61261
        row = times[0]["rows"][0]
        assert row["rank"] == 1 and row["ms"] == 19465 and row["car_name"] == "2019 Formula E Audi"
        assert get("/retr0/admin/server_variables") == (200, {})
        raw = _json.dumps([get(p)[1] for p in ("/retr0/admin/sales", "/retr0/admin/times", "/retr0/admin/players")])
        assert "salt" not in raw and "token" not in raw
    finally:
        conn.close(); httpd.shutdown(); httpd.server_close()


def test_car_catalogue_reads_only_file_names(tmp_path):
    import car_catalogue as cat
    d = tmp_path / "files" / ".depot" / "vehicles" / "data"; d.mkdir(parents=True)
    for n in ("383_2019_formula_e_envision_audi_e-tron_fe06.bin.nct", "28_2013_mclaren_mp4-12c.bin.nct",
              "113_2006_nissan_350z_(z33).bin.nct", "car.gearbox.nct", "383_livery_01.nct"):
        (d / n).write_bytes(b"\x00")
    cars = cat.catalogue(cat.names_from_folder(str(tmp_path / "files")))
    assert [(c["id"], c["name"]) for c in cars] == [
        (28, "2013 McLaren MP4-12C"), (113, "2006 Nissan 350Z (Z33)"),
        (383, "2019 Formula E Envision Audi e-tron FE06")]
    out = tmp_path / "cars.json"
    assert cat.main(["--out", str(out), "--from-folder", str(tmp_path)]) == 0
    assert len(__import__("json").loads(out.read_text())["cars"]) == 3
    with pytest.raises(ValueError):
        cat.names_from_folder(str(tmp_path / "nowhere"))


def test_admin_race_teams_edit_move_leader_delete(service):
    rt = service._rt_state()
    rt["members"].update({"p1": 1, "p2": 2, "p3": 3})
    rt["teams"]["1"] = {"name": "Alpha", "tag": "AA", "motto": "", "description": "", "private": False,
                        "leader": 1, "members": [1, 2], "wall": [], "created": 0}
    rt["teams"]["2"] = {"name": "Beta", "tag": "BB", "motto": "", "description": "", "private": True,
                        "leader": 3, "members": [3], "wall": [], "created": 0}
    view = service.admin_race_teams()
    assert [t["name"] for t in view["teams"]] == ["Alpha", "Beta"]
    assert {p["id"]: p["team"] for p in view["players"]} == {1: 1, 2: 1, 3: 2}
    with pytest.raises(ValueError):
        service.admin_race_team({"action": "edit", "team": "1", "tag": "BB"})     # tag taken
    service.admin_race_team({"action": "edit", "team": "1", "motto": "Go", "private": "1"})
    assert rt["teams"]["1"]["motto"] == "Go" and rt["teams"]["1"]["private"] is True
    service.admin_race_team({"action": "leader", "team": "1", "member": "2"})
    assert rt["teams"]["1"]["leader"] == 2
    service.admin_race_team({"action": "add", "team": "1", "member": "3"})       # move empties team 2
    assert rt["teams"]["1"]["members"] == [1, 2, 3] and "2" not in rt["teams"]
    service.admin_race_team({"action": "remove", "team": "1", "member": "2"})    # leader leaves -> next
    assert rt["teams"]["1"]["leader"] == 1
    service.admin_race_team({"action": "delete", "team": "1"})
    assert rt["teams"] == {}
    assert list((service.store.dir / "backups" / "race_teams").glob("state_*_delete.json"))


def test_asset_tool_pack_replace_keeps_res_length_and_verifies(tmp_path):
    import hashlib, io, zipfile, zlib
    import asset_tool as at
    files = {"/a/plain.txt": b"hello", "/a/packed.bin": b"x" * 500}
    lines, pack = [], b""
    for path, data in files.items():
        stored = data if path.endswith(".txt") else b"FMASZ1" + zlib.compress(data)
        lines.append(f"{path}\t{hashlib.md5(stored).hexdigest()}\t{len(stored)}\t{len(data)}")
        pack += struct.pack("<II", at.djb2_key(path), len(stored)) + stored
    text = ("\n".join(lines) + "\n").encode()
    (tmp_path / "client").mkdir()
    with zipfile.ZipFile(tmp_path / "client" / "res.zip", "w") as z:
        z.writestr("res/asset_list_t.txt", text, compress_type=zipfile.ZIP_DEFLATED)
        z.writestr("res/other.txt", b"ui", compress_type=zipfile.ZIP_DEFLATED)
        z.writestr(at.PAD_NAME, b"\0" * 4000)
    size = (tmp_path / "client" / "res.zip").stat().st_size
    (tmp_path / "cdn" / "rr3" / "live" / "asset_list_t").mkdir(parents=True)
    (tmp_path / "cdn" / "rr3" / "live" / "asset_list_t" / f"{hashlib.md5(text).hexdigest()}.bin").write_bytes(pack)
    s = at.Server(tmp_path)

    class A:
        def __init__(self, *args): self.args = list(args)
    assert at.cmd_verify(s, A("asset_list_t"))["good"]
    (tmp_path / "new.bin").write_bytes(b"y" * 900)
    r = at.cmd_pack_replace(s, A("asset_list_t", "/a/packed.bin", str(tmp_path / "new.bin")))
    assert r["new_pack"] != r["old_pack"] and (tmp_path / "client" / "res.zip").stat().st_size == size
    assert at.cmd_verify(s, A("asset_list_t"))["good"]
    at.cmd_pack_extract(s, A("asset_list_t", "/a/packed.bin", str(tmp_path / "out.bin")))
    assert (tmp_path / "out.bin").read_bytes() == b"y" * 900
    at.cmd_res_restore(s, A(r["backup"]))                   # undo: old list, old pack still served
    assert at.cmd_packs(s, A())["packs"][0]["state"] == "ok"


def _first_part(raw):
    reply = cc.unwrap(raw)
    (n,) = struct.unpack_from("<I", reply, 28)
    return reply[32:32 + n]


def _parse_gsm_list(part):
    """Mirror of the client's list parser 0x1ce9fb8."""
    r = cc._Reader(part)
    old, has, groups = r.u32(), r.u32(), r.u32()
    saves = []
    for _ in range(groups if has == 1 else 0):
        name = r.lp().decode()
        for _ in range(r.u32()):
            flag, sid, at = r.u32(), r.u32(), r.u32()
            desc, note = r.lp().decode(), r.lp().decode()
            extra = (r.u32(), r.u32(), r.u32())
            saves.append({"group": name, "flag": flag, "id": sid, "at": at, "desc": desc, "note": note})
    for s in saves:
        s["url"] = r.lp().decode()
    return old, has, saves


def test_cloud_save_backup_upload_list_and_restore(service):
    lst = [(47, 7277, struct.pack("<I", 1))]
    emu, k1 = (EMU_UA, "127.0.0.1"), (K1_UA, "192.168.0.50")
    assert _parse_gsm_list(_first_part(service.handle_post(_sync(lst), *emu))) == (0, 1, [])
    # upload: slot from 10660, then the boxed save by HTTP PUT (simulated through the store, as do_PUT does)
    part = _first_part(service.handle_post(_sync([(10660, 5638, cc.gsm_upload_request(
        0, "Ver=1,Prog=42,EventComp=3,RegComp=1", "note"))]), *emu))
    status, = struct.unpack_from("<I", part, 0)
    (klen,) = struct.unpack_from("<I", part, 4); key = part[8:8 + klen].decode()
    url = part[12 + klen:].decode()
    player, k = url.split("/retr0/cloudsave/")[1].split("/")
    assert status == 0 and k == key and len(player) == 12
    # not listed until the bytes arrive
    assert _parse_gsm_list(_first_part(service.handle_post(_sync(lst), *emu)))[2] == []
    p = service.store.cloudsave_path(player, key); p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"BOXED-SAVE"); assert service.store.cloud_upload_done(player, key, 10)
    old, has, saves = _parse_gsm_list(_first_part(service.handle_post(_sync(lst), *emu)))
    assert (old, has, len(saves)) == (0, 1, 1)
    s = saves[0]
    assert s["desc"].startswith("Ver=1,") and s["note"] == "note" and s["url"] == url and s["at"] > 0
    # sync download fallback (48/809) gives the same bytes, only to the owner
    dl = _first_part(service.handle_post(_sync([(48, 809, struct.pack("<II", s["id"], 0))]), *emu))
    assert dl == cc.gsm_download_response(True, b"BOXED-SAVE")
    assert _first_part(service.handle_post(_sync([(48, 809, struct.pack("<II", s["id"], 0))]), *k1)) \
        == cc.gsm_download_response(False, b"")
    # another device does not see it; a newer upload replaces what is listed
    assert _parse_gsm_list(_first_part(service.handle_post(_sync(lst), *k1)))[2] == []
    part = _first_part(service.handle_post(_sync([(10660, 5638, cc.gsm_upload_request(0, "Ver=1,Prog=43", ""))]), *emu))
    (klen,) = struct.unpack_from("<I", part, 4); key2 = part[8:8 + klen].decode()
    service.store.cloud_upload_done(player, key2, 5)
    assert _parse_gsm_list(_first_part(service.handle_post(_sync(lst), *emu)))[2][0]["desc"] == "Ver=1,Prog=43"


def test_cloud_save_upload_confirmation(service):
    emu = (EMU_UA, "127.0.0.1")
    part = _first_part(service.handle_post(_sync([(10660, 5638, cc.gsm_upload_request(0, "G=1,M=2", ""))]), *emu))
    (klen,) = struct.unpack_from("<I", part, 4); key = part[8:8 + klen].decode()
    player = part[12 + klen:].decode().split("/retr0/cloudsave/")[1].split("/")[0]
    done = lambda k, ok=1: _first_part(service.handle_post(
        _sync([(10661, 5639, cc.lp_string(k) + struct.pack("<I", ok))]), *emu))
    assert done(key) == struct.pack("<I", 0)              # PUT not arrived yet
    service.store.cloud_upload_done(player, key, 3)
    assert done(key) == struct.pack("<I", 1)
    assert done(key, 0) == struct.pack("<I", 0)           # client says its PUT failed
    assert done("nope") == struct.pack("<I", 0)


def test_admin_cloud_saves_copy_offer_delete(service):
    emu, k1 = (EMU_UA, "127.0.0.1"), (K1_UA, "192.168.0.50")
    lst = [(47, 7277, struct.pack("<I", 1))]

    def upload(dev, desc, data):
        part = _first_part(service.handle_post(_sync([(10660, 5638, cc.gsm_upload_request(0, desc, ""))]), *dev))
        (klen,) = struct.unpack_from("<I", part, 4); key = part[8:8 + klen].decode()
        player = part[12 + klen:].decode().split("/retr0/cloudsave/")[1].split("/")[0]
        p = service.store.cloudsave_path(player, key); p.parent.mkdir(parents=True, exist_ok=True); p.write_bytes(data)
        service.store.cloud_upload_done(player, key, len(data))
        return player

    emu_key = upload(emu, "M=1", b"EMU-OLD")
    upload(emu, "M=2", b"EMU-NEW")
    service.handle_post(_sync([]), *k1)
    k1_key = next(p["key"] for p in service.player_list() if p["model"] == "SHIELD Tablet K1")
    view = service.admin_cloud_saves()
    assert [s["summary"] for s in view["saves"]] == ["M=2", "M=1"] and view["saves"][0]["offered"]
    assert "key" not in view["saves"][0]
    old_id = view["saves"][1]["id"]
    # copy the older emulator backup to the K1: the K1 now lists it and can download it
    new_id = service.admin_cloud_save({"action": "copy", "id": str(old_id), "to": k1_key})["id"]
    _, _, saves = _parse_gsm_list(_first_part(service.handle_post(_sync(lst), *k1)))
    assert [s["id"] for s in saves] == [new_id] and saves[0]["desc"] == "M=1"
    dl = _first_part(service.handle_post(_sync([(48, 809, struct.pack("<II", new_id, 0))]), *k1))
    assert dl == cc.gsm_download_response(True, b"EMU-OLD")
    # offer: the emulator's older backup becomes the one it restores
    service.admin_cloud_save({"action": "offer", "id": str(old_id)})
    assert _parse_gsm_list(_first_part(service.handle_post(_sync(lst), *emu)))[2][0]["id"] == old_id
    # delete moves the bytes aside; the list falls back to the remaining backup
    service.admin_cloud_save({"action": "delete", "id": str(old_id)})
    assert _parse_gsm_list(_first_part(service.handle_post(_sync(lst), *emu)))[2][0]["desc"] == "M=2"
    assert any((service.store.dir / "cloudsave_deleted" / emu_key).iterdir())
    for bad in ({"action": "copy", "id": "999", "to": k1_key}, {"action": "copy", "id": str(new_id), "to": "nobody"},
                {"action": "zap", "id": "1"}, {"action": "offer"}):
        with pytest.raises(ValueError):
            service.admin_cloud_save(bad)


def _finish_request(times, own_slot=0):
    """A 10532 FinishedMatch request as the client builds it (0xce85dc): 12 u32 header (offset 24 = own slot),
    u32 n at 48, then per player (member, +0x80, time ms or 0xffffffff, place)."""
    head = struct.pack("<12I", 0x1d2d, 0x6b12d340, 1, 1, 0, 0, own_slot, 0, 0x55, 0, 0, 0)
    body = struct.pack("<I", len(times)) + b"".join(struct.pack("<4I", mid, 1, t, 0) for mid, t in times)
    return head + body + struct.pack("<2I", 0, 0)


def test_finished_match_reply_is_held_until_every_player_reported(service, monkeypatch):
    # Run 57: an empty reply to the first finisher left its results header on "DNF" (state 7 -> screen ends,
    # header built without results). The reply must wait for the slower player's report instead.
    monkeypatch.setenv("RETR0_MP_FINISH_HOLD", "5")
    first = {}

    def first_finisher():
        t0 = __import__("time").time()
        first["reply"] = service._mp_finished_match(1, _finish_request([(1, 197242), (2, 0xffffffff)], 1))
        first["held"] = __import__("time").time() - t0

    th = threading.Thread(target=first_finisher)
    th.start()
    th.join(0.4)
    assert th.is_alive(), "the first finisher's reply must be held while player 2 is still racing"
    second = service._mp_finished_match(2, _finish_request([(1, 0xffffffff), (2, 197644)], 0))
    th.join(3)
    assert not th.is_alive()
    assert 0.3 < first["held"] < 3
    for reply in (first["reply"], second):
        assert len(reply) == 88
        (n,) = struct.unpack_from("<I", reply, 32)
        rows = [struct.unpack_from("<6I", reply, 36 + 24 * i) for i in range(n)]
        assert rows == [(1, 1, 1, 197242, 0, 0), (2, 2, 1, 197644, 0, 0)]


def test_finished_match_hold_gives_up_with_an_empty_reply(service, monkeypatch):
    monkeypatch.setenv("RETR0_MP_FINISH_HOLD", "0.2")
    assert service._mp_finished_match(1, _finish_request([(1, 100000), (2, 0xffffffff)], 1)) == b""
