"""Build the RETR0 client from the original Real Racing 3 14.0.1 APK (arm64 libRealRacing3.so patch only).

Never touches the original APK: reads it and writes new files to the output folder.

Steps
  1. Assemble store_grant_patch.S and compile retr0_redirect.c with the NDK clang, link both with cave.ld into the
     unused zero padding before .text (va 0x9876c8, 0x938 bytes).
  2. Check the cave is empty and that every hooked instruction is exactly the vanilla one, then write the code and
     one `b <handler>` per hook (5 hooks: store packages, store packs, player name, racing code, server redirect).
  3. Fix the library's zip CRC (local + central header). The library is stored, so its size and offset are unchanged.
  4. zip-align (16 KB pages for the stored .so) and write a debug-signed copy.
  5. Write patch_data.json: the pre-built cave bytes and each hook's expected/new bytes, for a planned standalone
     patcher that will need no NDK, Java or SDK tools.

Outputs: rr3_14.0.1_retr0_client.apk (in-place swap), rr3_14.0.1_retr0_client_signed.apk (new install),
patch_data.json.
"""
import hashlib, json, os, re, struct, subprocess, sys, tempfile, zlib, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SRC_APK = ROOT / "00_ORIGINAL/APK/real-racing-3-14-0-1.apk"
OUT_DIR = ROOT / "08_TESTING/runtime/out/apk"
OUT_APK = OUT_DIR / "rr3_14.0.1_retr0_unaligned.apk"
CLIENT_APK = OUT_DIR / "rr3_14.0.1_retr0_client.apk"
CLIENT_SIGNED = OUT_DIR / "rr3_14.0.1_retr0_client_signed.apk"
PATCH_DATA = OUT_DIR / "patch_data.json"
SDK = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Android/Sdk"
BUILD_TOOLS = SDK / "build-tools/36.0.0"
NDK = SDK / "ndk/28.2.13676358/toolchains/llvm/prebuilt/windows-x86_64/bin"
DEBUG_KEYSTORE = Path.home() / ".android/debug.keystore"
LIB = "lib/arm64-v8a/libRealRacing3.so"
EXPECT_SHA = "dcfe3788004444bd69e2fb839c18a973b488e94f46f1b818b6c005afdcad1d5f"
# The same 14.0.1 APK as installed on a device (base.apk): only the signing block bytes differ (same EA certificate,
# same entries). Accepted too, as build_link.py does; every hooked instruction is still checked byte for byte.
ACCEPT_SHAS = {EXPECT_SHA, "eb38c10386ddbba2cb121ed3867822623f6b82df86e962e003667d4fac404e3d"}

CAVE, CAVE_LEN = 0x9876C8, 0x938          # zero padding between .eh_frame and .text (RX segment)
SYMS = {
    # store preservation grants (SP-14)
    "orig_continue": 0xB8D6E8, "pack_continue": 0x13EF7EC, "store_lookup": 0xB84354, "reward_parse": 0xCEE2E0,
    "mtx_can_award": 0xB873C0, "mtx_award": 0xB879FC, "reward_dtor": 0xA36FEC,
    "save_request": 0x13A14B8, "game_log": 0x109FA18,
    "got_store_mgr": 0x1F6DDF0, "got_save_mgr": 0x1F6D818,
    # username (SV-27): player-name function, racing-code submit, libc PLT stubs, spare state bytes
    "name_continue": 0x135E948, "promo_continue": 0x1516B20, "str_assign": 0x15DA06C,
    "fopen": 0x1E17CE0, "fclose": 0x1E17CF0, "fgets": 0x1E18AD0, "fputs": 0x1E18AE0, "malloc": 0x1E18BA0,
    "name_slot": 0x1F9C1A0,
    # native server redirect: request-to-Java wrapper, 1 spare byte for the log counter
    "redir_continue": 0x1CE3510, "redir_log_count": 0x1F9C19F,
}
# (address, vanilla first instruction, handler symbol, what it is)
HOOKS = [
    (0xB8D6E4, "ff4302d1", "grant_entry", "NimbleMTX::PurchaseStoreProduct: sub sp, sp, #0x90"),
    (0x13EF7E8, "e80f19fc", "pack_entry", "PackManager pack purchase: str d8, [sp, #-0x70]!"),
    (0x135E944, "ff0307d1", "name_entry", "player-name function: sub sp, sp, #0x1c0"),
    (0x1516B1C, "ffc305d1", "promo_entry", "racing-code submit: sub sp, sp, #0x170"),
    (0x1CE350C, "ff8303d1", "redir_entry", "CloudCell request -> Java HttpRequest wrapper: sub sp, sp, #0xe0"),
]
# Single-instruction fixes, no cave code: (address, vanilla instruction, new instruction, what it is)
WORD_PATCHES = [
    # Level-4 crash (FINDINGS_LOG 2026-11-25, run 42): once Championships unlock, the UpgradeDiscountPopupHandler
    # update (0x1528f64) looks up series 1751 from data/upgrade_discount_popups.dat.nct, gets null and reads
    # [x0+0x50] at 0x1528ffc. Turning its "championships unlocked?" test into an unconditional branch to the
    # function's own exit disables that offer (the path the game already takes below level 4).
    (0x1528F98, "740a0036", "b 0x15290e4",
     "UpgradeDiscountPopupHandler update: tbz w20, #0, 0x15290e4 -> b 0x15290e4 (offer disabled)"),
    # Time Trial login gate (run 46): these call sites ask "is the player logged in?" (0xcd8578) before showing
    # "PLEASE LOG IN" / GAMETEXT_LOG_IN_REQUIRED_TTC or before submitting a time and group rewards. Each call
    # becomes `mov w0, #1` so Time Trials behave as logged in. Race Teams, multiplayer, ads and sales keep the
    # real check. Left alone: 0xc414ac (x25 is null on that path and the "logged in" branch reads [x25+5]), and
    # 0xc4149c / 0xc42e38 (run 46 bisection on the emulator: with either forced, the Weekly Time Trial card shows
    # "Connection error"; with only the sites below it shows the event, its 8 reward groups and full Drive).
    (0xC417B4, "715b0294", "word 20008052", "LimitedTimeSeries 0xc41344 (PLEASE LOG IN): bl is_logged_in -> mov w0, #1"),
    (0xDCABEC, "6336fc97", "word 20008052", "EventsScreen 0xdcaa48 (LOG IN REQUIRED TTC): bl is_logged_in -> mov w0, #1"),
    (0xF2FAF4, "a1a2f697", "word 20008052", "GameOver task 0xf2fa40 (result/group): bl is_logged_in -> mov w0, #1"),
    (0xF37444, "4d84f697", "word 20008052", "GameOver task 0xf37324: bl is_logged_in -> mov w0, #1"),
    (0x149AE28, "d4f5e097", "word 20008052", "CarSelectMenu 0x149ade0: bl is_logged_in -> mov w0, #1"),
    # Weekly Time Trial card (run 46): once the leaderboard holds the player's own row the card picks state 3
    # ("own result", 0xaf8b84) and shows "Connection error" on the emulator; state 4 (no own row) shows the event,
    # rewards and time left. The post-race task needs that row (0xf49f3c -> 0xce36b8), so the server sends it and
    # the card is kept on state 4: mov w8, #3 -> mov w8, #4.
    (0xAF8B84, "68008052", "word 88008052", "Time trial card 0xaf8a74: own-result state 3 -> 4 (rewards view)"),
    # Unlimited Drive (run 46): DriverPoints (Character+0x178) keeps the protected amount at +0x18 and the
    # maximum at +0x30. Every reader calls GetAmount 0xcab1e0 (`add x0, x0, #0x18; b get_protected_int`); reading
    # +0x30 instead makes Drive always full, so Time Trials can be raced any number of times.
    (0xCAB1E0, "00600091", "word 00c00091", "DriverPoints::GetAmount: add x0, x0, #0x18 -> #0x30 (always full)"),
    # Online Multiplayer 3G gate (run 47): 0xcd5ae4 compares Java getMobileDataType() (the subtype name, e.g. "HSPA")
    # with a list of ACCEPTED (fast) mobile types and stores "found" in byte 0x1f9be30 (0xcd0c28 returns it). The
    # multiplayer check 0xf7a3e4: on mobile data (0xcd9380) and not found -> GAMETEXT_ONLINE_MULTIPLAYER_REQUIRES_4G
    # ("You are on a 3G connection"). Store 1 instead: every mobile type counts as fast. Needed on the emulator,
    # whose only network is emulated HSPA mobile data (its Wi-Fi simulator does not start). (A first try stored 0,
    # which is the blocked case.)
    (0xCD5C50, "e9079f1a", "word 29008052", "fast-mobile-network flag: cset w9, ne -> mov w9, #1"),
    # Online Multiplayer Race Now (run 47): MainMenuManager 0x14ca0fc shows GAMETEXT_OMP_SOCIAL_MEDIA_NOT_AUTHENTICATED
    # ("Please log in to a social network account to enter Online Multiplayer") when is_logged_in 0xcd8578 is false.
    (0x14CA1B8, "f038e097", "word 20008052", "MainMenuManager OMP entry: bl is_logged_in -> mov w0, #1"),
    # Online Multiplayer card rating box (run 48, owner: "RATING PENDING"): OnlineMultiplayerCard_Details 0xa9c7b0
    # shows the rating (schedule "Player Rating" +0x1ac, from the schedule reply) only when the card is not syncing,
    # the schedule has no unsynced matches (+0x6a8 == +0x6b0), is_logged_in and the last played schedule is valid
    # (0xf75370); otherwise the RATING PENDING element. Offline is_logged_in is false, so the rating never showed.
    (0xA9C818, "58ef0894", "word 20008052", "OMP card rating box 0xa9c7b0: bl is_logged_in -> mov w0, #1"),
    # Store availability (run 51, SP-25; owner: "Patch the check"): 0xb843d8 is the StoreManager wrapper that tail-calls
    # the store backend's virtual "is available" (vtable +0x28). With no Google account (the emulator) Nimble's Google
    # Play billing never starts, so it is false and PackManager's pack purchase 0x13ef7e8 (and StorePackCard2) stop
    # with "sign into a valid Google Play Store account" before the grant (SP-23/24) runs. Every store product is now
    # granted by the cave code and nothing is sent to Google Play, so the store is always reported available:
    # ldr x0, [x0, #8]; ldr x8, [x0] -> mov w0, #1; ret.
    (0xB843D8, "000440f9", "word 20008052", "store available 0xb843d8: ldr x0, [x0, #8] -> mov w0, #1"),
    (0xB843DC, "080040f9", "word c0035fd6", "store available 0xb843dc: ldr x8, [x0] -> ret"),
    # Race Teams login gate (run 54; owner: "Next up, race teams"): RaceTeamLandingPage 0xeade30 shows "Log in to
    # access Race Teams" and every RaceTeamManager check (0xfa96b0 "can use Race Teams", the toaster/notification,
    # sync and contribution gates in 0xfa8000-0xfc8000) needs is_logged_in 0xcd8578 (a social-network login). All 16
    # calls there become `mov w0, #1`; the other checks (level 0x1600, feature bit 0x2a, team id) stay as they are.
    *[(a, v, "word 20008052", "Race Teams: bl is_logged_in -> mov w0, #1") for a, v in (
        (0xEADE70, "c2a9f897"), (0xFA9444, "4dbcf497"), (0xFA9728, "94bbf497"), (0xFA99D8, "e8baf497"),
        (0xFAC034, "51b1f497"), (0xFAC3C8, "6cb0f497"), (0xFAF6BC, "afa3f497"), (0xFB0CF8, "209ef497"),
        (0xFB1A40, "ce9af497"), (0xFB6ACC, "ab86f497"), (0xFBCC9C, "376ef497"), (0xFBEFDC, "6765f497"),
        (0xFC5138, "104df497"), (0xFC5238, "d04cf497"), (0xFC5344, "8d4cf497"), (0xFC5480, "3e4cf497"))],
]

# 32-bit library (lib/armeabi-v7a, Thumb-2; code vaddr == file offset), for 32-bit devices such as the SHIELD K1
# (run 47). Same fixes as above, found again in the 32-bit code: (address, vanilla bytes, new bytes, what).
# Thumb `movs r0, #1` = 0120, `nop` = 00bf.
LIB32 = "lib/armeabi-v7a/libRealRacing3.so"
WORD_PATCHES_32 = [
    # MainMenuManager OMP entry (arm64 0x14ca1b8): bl 0x6982d0 (is_logged_in) -> movs r0, #1; nop.
    # GAMETEXT_OMP_SOCIAL_MEDIA_NOT_AUTHENTICATED referenced at 0xca4a7a; preceded by the 3G checks 0xca49bc/0xca49c2.
    (0xCA49CC, "f3f580f4", "012000bf", "MainMenuManager OMP entry: bl is_logged_in -> movs r0, #1; nop"),
    # Login checks matched to the arm64 sites by the nearest is_logged_in call before the same GAMETEXT string
    # (35 calls of 0x6982d0 in the 32-bit code; arm64 has 36). Each is `bl` + `cbz r0` / `cmp r0, #0`.
    (0x62651A, "71f0d9fe", "012000bf", "LimitedTimeSeries PLEASE LOG IN (arm64 0xc417b4; string ref 0x626550)"),
    (0x74E5A4, "49f794fe", "012000bf", "EventsScreen LOG IN REQUIRED TTC (arm64 0xdcabec; string ref 0x74e5bc)"),
    (0x85D7B2, "3af68dfd", "012000bf", "GameOver task result/group (arm64 0xf2faf4; matched by position, MEDIUM)"),
    (0x86308A, "35f621f9", "012000bf", "GameOver task (arm64 0xf37444; string ref 0x863112)"),
    (0xC816EA, "16f6f1f5", "012000bf", "CarSelectMenu (arm64 0x149ae28; string ref 0xc8171a)"),
    # Level-4 crash, 32-bit (arm64 0x1528f98): K1 tombstone 2026-11-26 23:33, SIGSEGV null+0x28 at 0xcec7c8 in the
    # UpgradeDiscountPopupHandler update 0xcec74c (same shape: two calls, `cmp r5,#0; it ne; cmpne r0,#0; beq exit`,
    # then +0x1954 == 1 and a flag byte). beq 0xcec784 -> b 0xcec784: the offer is never shown (as on arm64).
    (0xCEC772, "07d0", "07e0", "UpgradeDiscountPopupHandler update: beq exit -> b exit (offer disabled)"),
    # OMP card rating box (arm64 0xa9c818): same shape - ldr [sl,#0x25c] schedule, bl is_logged_in, bl 0x892118
    # (last played schedule valid), then element 0x5bd65b14; GAMETEXT_OMP_RATING_INCREASE referenced at 0x4e3e1e.
    (0x4E3C5A, "b4f139fb", "012000bf", "OMP card rating box: bl is_logged_in -> movs r0, #1; nop"),
    # Store availability (arm64 0xb843d8) is NOT patched on 32-bit (run 52): forcing the matching wrapper 0x59793c
    # (vtable +0x14) to return 1 emptied the M$/R$/Gold tabs on the K1 ("Connection error" on the R$ "+"), verified by
    # bisecting LAN clients on the K1. 32-bit devices with Google Play do not need it.
    # Race Teams login gate (arm64 list above): RaceTeamLandingPage 0x7fae60 (vtable FrontEnd2::RaceTeamLandingPage,
    # GAMETEXT_RACE_TEAMS_LANDING_FEATURE_LOCKED) and the 15 RaceTeamManager calls 0x8b91a2-0x8cc910 (arm64 has the
    # same 15 in 0xfa9444-0xfc5480, same order).
    *[(a, v, "012000bf", "Race Teams: bl is_logged_in -> movs r0, #1; nop") for a, v in (
        (0x7FAE88, "9df622fa"), (0x8B91A2, "dff595f8"), (0x8B938A, "def5a1ff"), (0x8B955A, "def5b9fe"),
        (0x8BB04E, "ddf53ff9"), (0x8BB2DE, "dcf5f7ff"), (0x8BD808, "daf562fd"), (0x8BE5A4, "d9f594fe"),
        (0x8BECF4, "d9f5ecfa"), (0x8C20AA, "d6f511f9"), (0x8C6668, "d1f532fe"), (0x8C7E2A, "d0f551fa"),
        (0x8CC64A, "cbf541fe"), (0x8CC6EC, "cbf5f0fd"), (0x8CC844, "cbf544fd"), (0x8CC910, "cbf5defc"))],
]
# 32-bit store grants (run 49; owner: the K1 store asked for an internet connection): store_grant_patch32.S, Thumb-2,
# placed over the never-shown Dear ImGui demo docking text (see cave32.ld). Function addresses + 1 = Thumb, so lld
# emits BL (not BLX) to them.
CAVE32_TEXT, CAVE32_TEXT_LEN, CAVE32 = 0x266A68, 1172, 0x266A70     # text length without its NUL
CAVE32_TEXT_HEAD = b"When docking is enabled, you can ALWAYS dock MOST window into another!"
SYMS32 = {
    "orig_continue32": 0x59E7AC | 1, "pack_continue32": 0xBF84F8 | 1, "store_lookup32": 0x5978F0 | 1,
    "reward_parse32": 0x6A6D00 | 1, "mtx_can_award32": 0x5999E4 | 1, "mtx_award32": 0x599F34 | 1,
    "reward_dtor32": 0x498A28 | 1, "save_request32": 0xBBD414 | 1, "game_log32": 0x974490 | 1,
    "got_store_mgr32": 0x16775F0, "got_save_mgr32": 0x1677300,
}
# (address, vanilla first 4 bytes = push {r4-r7,lr}; add r7, sp, #0xc, handler, what)
HOOKS_32 = [
    (0x59E7A8, "f0b503af", "grant_entry32", "NimbleMTX::PurchaseStoreProduct (32-bit)"),
    (0xBF84F4, "f0b503af", "pack_entry32", "PackManager pack purchase (32-bit)"),
]

# Optional features (run 57; owner: "what options can we give the user to patch their game"). Every single-instruction
# patch above belongs to exactly one feature; the hooks (server redirect, store grants, player name / racing code) share
# one cave and are always applied. Default: every feature on, which is the build as it was before options existed
# (byte-identical output). (name, title, default)
FEATURES = [
    ("level4_fix", "Level 4 crash fix (the 'exclusive offer' that crashes once Championships unlock)", True),
    ("time_trials", "Time Trials without a social-network login (and the Weekly Time Trial card's event view)", True),
    ("multiplayer", "Online Multiplayer: no login or 3G block, rating shown instead of RATING PENDING", True),
    ("race_teams", "Race Teams without a social-network login", True),
    ("store_available", "Store always available without a Google account (64-bit only)", True),
    ("unlimited_drive", "Unlimited Drive: Drive always full (a gameplay change; 64-bit only)", True),
]
FEATURE_NAMES = [f[0] for f in FEATURES]
_F64 = {0x1528F98: "level4_fix", 0xAF8B84: "time_trials", 0xCAB1E0: "unlimited_drive",
        0xB843D8: "store_available", 0xB843DC: "store_available",
        **dict.fromkeys((0xC417B4, 0xDCABEC, 0xF2FAF4, 0xF37444, 0x149AE28), "time_trials"),
        **dict.fromkeys((0xCD5C50, 0x14CA1B8, 0xA9C818), "multiplayer")}
_F32 = {0xCEC772: "level4_fix", 0xCA49CC: "multiplayer", 0x4E3C5A: "multiplayer",
        **dict.fromkeys((0x62651A, 0x74E5A4, 0x85D7B2, 0x86308A, 0xC816EA), "time_trials")}


def feature_of(table: dict, addr: int, what: str) -> str:
    f = "race_teams" if what.startswith("Race Teams:") else table.get(addr)
    assert f in FEATURE_NAMES, f"patch 0x{addr:x} ({what}) has no feature"
    return f


ENABLED = set(FEATURE_NAMES)        # set by configure()
ABI = "both"                        # both | arm64 | armv7 (which libRealRacing3.so the APK keeps)
CFLAGS = ["--target=aarch64-linux-android", "-Os", "-fno-pic", "-fno-pie", "-fno-unroll-loops", "-fno-vectorize",
          "-fno-slp-vectorize", "-ffreestanding", "-fno-builtin", "-mgeneral-regs-only",
          "-fno-stack-protector", "-fno-jump-tables", "-fno-asynchronous-unwind-tables", "-fno-unwind-tables"]


def tool(name: str) -> str:
    exe = NDK / (name + ".exe")
    return str(exe if exe.exists() else NDK / name)


def build_handler(tmp: Path):
    s_obj, c_obj, elf = tmp / "p.o", tmp / "r.o", tmp / "p.elf"
    subprocess.run([tool("clang"), "--target=aarch64-linux-android", "-c", str(HERE / "store_grant_patch.S"),
                    "-o", str(s_obj)], check=True)
    subprocess.run([tool("clang"), *CFLAGS, "-c", str(HERE / "retr0_redirect.c"), "-o", str(c_obj)], check=True)
    ld = [tool("ld.lld"), "-static", "--no-rosegment", "-T", str(HERE / "cave.ld"), "-o", str(elf), str(s_obj), str(c_obj)]
    ld += [f"--defsym={k}=0x{v:x}" for k, v in SYMS.items()]
    subprocess.run(ld, check=True)
    # Only .text is copied into the cave, so any other allocated section (.got, .data, ...) would be missing at run
    # time: refuse it.
    secs = subprocess.run([tool("llvm-readelf"), "-S", "-W", str(elf)], check=True, capture_output=True, text=True).stdout
    row = re.compile(r"^\s*\[\s*\d+\]\s+(\S+)\s+\S+\s+[0-9a-f]+\s+[0-9a-f]+\s+[0-9a-f]+\s+[0-9a-f]+\s+([A-Za-z]*)\s")
    rows = [m.groups() for m in map(row.match, secs.splitlines()) if m]
    assert any(n == ".text" for n, _ in rows), secs
    extra = [n for n, flags in rows if "A" in flags and n != ".text"]
    assert not extra, f"unexpected allocated sections in the patch: {extra}"
    subprocess.run([tool("llvm-objcopy"), "-O", "binary", "--only-section=.text", str(elf), str(tmp / "p.bin")], check=True)
    nm = subprocess.run([tool("llvm-nm"), str(elf)], check=True, capture_output=True, text=True).stdout
    syms = {p[2]: int(p[0], 16) for p in (l.split() for l in nm.splitlines()) if len(p) == 3}
    kinds = {p[1] for p in (l.split() for l in nm.splitlines()) if len(p) == 3}
    assert not kinds & set("dDbB"), f"patch code must not have writable data: {kinds}"
    return (tmp / "p.bin").read_bytes(), syms


def build_handler32(tmp: Path):
    """Assemble and link store_grant_patch32.S (Thumb-2) at CAVE32; returns (code bytes, symbols)."""
    obj, elf = tmp / "p32.o", tmp / "p32.elf"
    subprocess.run([tool("clang"), "--target=armv7a-linux-androideabi", "-mthumb", "-c",
                    str(HERE / "store_grant_patch32.S"), "-o", str(obj)], check=True)
    ld = [tool("ld.lld"), "-static", "--no-rosegment", "-T", str(HERE / "cave32.ld"), "-o", str(elf), str(obj)]
    ld += [f"--defsym={k}=0x{v:x}" for k, v in SYMS32.items()]
    subprocess.run(ld, check=True)
    subprocess.run([tool("llvm-objcopy"), "-O", "binary", "--only-section=.text", str(elf), str(tmp / "p32.bin")], check=True)
    nm = subprocess.run([tool("llvm-nm"), str(elf)], check=True, capture_output=True, text=True).stdout
    syms = {p[2]: int(p[0], 16) for p in (l.split() for l in nm.splitlines()) if len(p) == 3}
    return (tmp / "p32.bin").read_bytes(), syms


def thumb_bw(src: int, dst: int) -> bytes:
    """Thumb-2 B.W (encoding T4) from src to the Thumb address dst."""
    off = (dst & ~1) - (src + 4)
    assert -(1 << 24) <= off < (1 << 24) and off % 2 == 0
    s = (off >> 24) & 1
    i1, i2 = (off >> 23) & 1, (off >> 22) & 1
    j1, j2 = (1 - (i1 ^ s)) & 1, (1 - (i2 ^ s)) & 1
    hi = 0xF000 | (s << 10) | ((off >> 12) & 0x3FF)
    lo = 0x9000 | (j1 << 13) | (j2 << 11) | ((off >> 1) & 0x7FF)
    return struct.pack("<HH", hi, lo)


def branch(src: int, dst: int) -> bytes:
    off = (dst - src) // 4
    assert -(1 << 25) <= off < (1 << 25)
    return struct.pack("<I", 0x14000000 | (off & 0x3FFFFFF))


def _member_span(data: bytearray, z: zipfile.ZipFile, name: str):
    info = z.getinfo(name)
    assert info.compress_type == zipfile.ZIP_STORED, f"{name} is not stored"
    lh = info.header_offset
    name_len, extra_len = struct.unpack_from("<HH", data, lh + 26)
    return info, lh, lh + 30 + name_len + extra_len


def read_member(data: bytearray, z: zipfile.ZipFile, name: str) -> bytearray:
    """A stored (uncompressed) APK member, checked against its CRC."""
    info, _, off = _member_span(data, z, name)
    body = bytearray(data[off:off + info.file_size])
    assert zlib.crc32(body) & 0xFFFFFFFF == info.CRC, f"{name} CRC mismatch"
    return body


def write_member(data: bytearray, z: zipfile.ZipFile, name: str, body: bytes) -> None:
    """Write a same-size stored member back in place and fix its CRC in the local and central headers."""
    info, lh, off = _member_span(data, z, name)
    assert len(body) == info.file_size
    data[off:off + len(body)] = body
    crc = zlib.crc32(body) & 0xFFFFFFFF
    struct.pack_into("<I", data, lh + 14, crc)                       # local header CRC
    eocd = data.rfind(b"PK\x05\x06")
    p, fixed = struct.unpack_from("<I", data, eocd + 16)[0], False
    while data[p:p + 4] == b"PK\x01\x02":
        n, e, c = struct.unpack_from("<HHH", data, p + 28)
        if data[p + 46:p + 46 + n].decode() == name:
            struct.pack_into("<I", data, p + 16, crc); fixed = True
        p += 46 + n + e + c
    assert fixed, f"{name} not in the central directory"


def main() -> int:
    data = bytearray(SRC_APK.read_bytes())
    assert hashlib.sha256(data).hexdigest() in ACCEPT_SHAS, "not the original RR3 14.0.1 APK (hash mismatch)"
    z = zipfile.ZipFile(SRC_APK)
    info = z.getinfo(LIB)
    assert info.compress_type == zipfile.ZIP_STORED
    lh = info.header_offset
    name_len, extra_len = struct.unpack_from("<HH", data, lh + 26)
    lib_off = lh + 30 + name_len + extra_len
    lib = data[lib_off:lib_off + info.file_size]
    assert zlib.crc32(lib) & 0xFFFFFFFF == info.CRC
    lib_sha_vanilla = hashlib.sha256(lib).hexdigest()

    with tempfile.TemporaryDirectory() as t:
        code, syms = build_handler(Path(t))
    assert len(code) <= CAVE_LEN, f"patch code {len(code)} bytes > cave {CAVE_LEN}"
    assert syms["grant_entry"] == CAVE
    assert lib[CAVE:CAVE + CAVE_LEN] == bytes(CAVE_LEN), "cave not empty"
    hooks_out = []
    for addr, expect, handler, what in HOOKS:
        assert lib[addr:addr + 4] == bytes.fromhex(expect), f"unexpected instruction at 0x{addr:x} ({what})"
        new = branch(addr, syms[handler])
        hooks_out.append({"address": addr, "expect": expect, "new": new.hex(), "handler": handler, "what": what})
    words_out = []
    for addr, expect, new, what in WORD_PATCHES:
        assert lib[addr:addr + 4] == bytes.fromhex(expect), f"unexpected instruction at 0x{addr:x} ({what})"
        if feature_of(_F64, addr, what) not in ENABLED:
            continue
        m = re.fullmatch(r"b 0x([0-9a-f]+)", new)
        w = re.fullmatch(r"word ([0-9a-f]{8})", new)
        assert m or w, f"unsupported word patch {new!r}"
        raw = branch(addr, int(m.group(1), 16)).hex() if m else w.group(1)
        words_out.append({"address": addr, "expect": expect, "new": raw, "what": what})
    lib[CAVE:CAVE + len(code)] = code
    for h in hooks_out:
        lib[h["address"]:h["address"] + 4] = bytes.fromhex(h["new"])
        print(f"hook 0x{h['address']:x} -> {h['handler']} 0x{syms[h['handler']]:x}")
    for w in words_out:
        lib[w["address"]:w["address"] + 4] = bytes.fromhex(w["new"])
        print(f"word 0x{w['address']:x}: {w['expect']} -> {w['new']} ({w['what']})")

    write_member(data, z, LIB, lib)

    # 32-bit library: byte patches only (no cave code)
    lib32 = read_member(data, z, LIB32)
    words32_out = []
    for addr, expect, new, what in WORD_PATCHES_32:
        old = bytes.fromhex(expect); rep = bytes.fromhex(new)
        assert len(old) == len(rep) and len(rep) % 2 == 0, f"bad 32-bit patch at 0x{addr:x}"
        assert lib32[addr:addr + len(old)] == old, f"unexpected bytes at 32-bit 0x{addr:x} ({what})"
        if feature_of(_F32, addr, what) not in ENABLED:
            continue
        lib32[addr:addr + len(rep)] = rep
        words32_out.append({"address": addr, "expect": expect, "new": new, "what": what})
        print(f"word32 0x{addr:x}: {expect} -> {new} ({what})")
    # 32-bit store grants (cave code over the unused ImGui demo text + two Thumb B.W hooks)
    with tempfile.TemporaryDirectory() as t:
        code32, syms32 = build_handler32(Path(t))
    assert syms32["grant_entry32"] & ~1 == CAVE32, hex(syms32["grant_entry32"])
    assert lib32[CAVE32_TEXT:CAVE32_TEXT + len(CAVE32_TEXT_HEAD)] == CAVE32_TEXT_HEAD, "32-bit cave text not found"
    assert lib32[CAVE32_TEXT + CAVE32_TEXT_LEN] == 0, "32-bit cave text length mismatch"
    assert CAVE32 + len(code32) <= CAVE32_TEXT + CAVE32_TEXT_LEN, f"32-bit patch code {len(code32)} bytes too long"
    lib32[CAVE32_TEXT] = 0                                   # the demo text becomes an empty string
    lib32[CAVE32:CAVE32 + len(code32)] = code32
    hooks32_out = []
    for addr, expect, handler, what in HOOKS_32:
        assert lib32[addr:addr + 4] == bytes.fromhex(expect), f"unexpected bytes at 32-bit 0x{addr:x} ({what})"
        new = thumb_bw(addr, syms32[handler])
        lib32[addr:addr + 4] = new
        hooks32_out.append({"address": addr, "expect": expect, "new": new.hex(), "handler": handler, "what": what})
        print(f"hook32 0x{addr:x} -> {handler} 0x{syms32[handler]:x} ({new.hex()})")
    print(f"32-bit patch code {len(code32)} bytes at 0x{CAVE32:x}")
    write_member(data, z, LIB32, lib32)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT_APK.write_bytes(data)
    if ABI != "both":
        drop_other_abi(OUT_APK, "lib/armeabi-v7a/" if ABI == "arm64" else "lib/arm64-v8a/")
    zipfile.ZipFile(OUT_APK).testzip()
    print("features: " + ", ".join(f + ("" if f in ENABLED else " (off)") for f in FEATURE_NAMES) + f"; CPUs: {ABI}")
    lib_sha = hashlib.sha256(lib).hexdigest()
    print(f"patch code {len(code)} of {CAVE_LEN} bytes at 0x{CAVE:x}; lib sha256 {lib_sha}")

    PATCH_DATA.write_text(json.dumps({
        "format": 1,
        "game": "Real Racing 3 14.0.1 (com.ea.games.r3_row, versionCode 14001)",
        "apk_sha256": EXPECT_SHA, "library": LIB,
        "library_sha256_vanilla": lib_sha_vanilla, "library_sha256_patched": lib_sha,
        "cave": {"address": CAVE, "length": CAVE_LEN, "code": code.hex()},
        "hooks": hooks_out,
        "word_patches": words_out,
        "library32": LIB32, "word_patches_32": words32_out,
        "cave32": {"text": CAVE32_TEXT, "address": CAVE32, "code": code32.hex()}, "hooks_32": hooks32_out,
        "features": {f: f in ENABLED for f in FEATURE_NAMES}, "abi": ABI,
    }, indent=1) + "\n", encoding="utf-8")
    print(f"patch data {PATCH_DATA}")
    build_client()
    return 0


def drop_other_abi(apk: Path, prefix: str) -> None:
    """Rewrite the APK without the members under prefix (the other CPU's library). Every other member keeps its
    name, date, compression and attributes; zipalign runs afterwards."""
    tmp = apk.with_suffix(".abi.apk")
    with zipfile.ZipFile(apk) as zin, zipfile.ZipFile(tmp, "w") as zout:
        dropped = 0
        for info in zin.infolist():
            if info.filename.startswith(prefix):
                dropped += 1
                continue
            zi = zipfile.ZipInfo(info.filename, date_time=info.date_time)
            zi.compress_type, zi.external_attr = info.compress_type, info.external_attr
            zout.writestr(zi, zin.read(info.filename))
    assert dropped, f"no {prefix} members"
    tmp.replace(apk)
    print(f"removed {dropped} member(s) under {prefix}")


def build_client() -> None:
    """zip-align the patched APK (16 KB pages for stored .so files) and write a debug-signed copy."""
    subprocess.run([str(BUILD_TOOLS / "zipalign.exe"), "-P", "16", "-f", "4", str(OUT_APK), str(CLIENT_APK)], check=True)
    OUT_APK.unlink()
    subprocess.run([str(BUILD_TOOLS / "zipalign.exe"), "-c", "-P", "16", "4", str(CLIENT_APK)], check=True)
    subprocess.run(["cmd", "/c", str(BUILD_TOOLS / "apksigner.bat"), "sign", "--ks", str(DEBUG_KEYSTORE),
                    "--ks-key-alias", "androiddebugkey", "--ks-pass", "pass:android", "--key-pass", "pass:android",
                    "--out", str(CLIENT_SIGNED), str(CLIENT_APK)], check=True)
    subprocess.run(["cmd", "/c", str(BUILD_TOOLS / "apksigner.bat"), "verify", str(CLIENT_SIGNED)], check=True)
    for p in (CLIENT_APK, CLIENT_SIGNED):
        print(f"client {p} sha256 {hashlib.sha256(p.read_bytes()).hexdigest()}")


def configure(argv: list[str]) -> None:
    """Optional overrides for use outside the project layout (defaults: the project's paths)."""
    import argparse
    global SRC_APK, OUT_DIR, OUT_APK, CLIENT_APK, CLIENT_SIGNED, PATCH_DATA, NDK, BUILD_TOOLS, DEBUG_KEYSTORE, ENABLED, ABI
    ap = argparse.ArgumentParser(
        description="Build the RETR0 client APK and patch_data.json from an original RR3 14.0.1 APK.",
        epilog="features (all on by default): " + "; ".join(f"{n} = {t}" for n, t, _ in FEATURES))
    ap.add_argument("--without", default="", help="comma-separated features to leave out (see below)")
    ap.add_argument("--abi", choices=("both", "arm64", "armv7"), default="both",
                    help="which game library to keep: both (default), arm64 (64-bit devices) or armv7 (32-bit devices)")
    ap.add_argument("--apk", type=Path, help="your original real-racing-3-14-0-1.apk (SHA-256 checked)")
    ap.add_argument("--out", type=Path, help="output folder")
    ap.add_argument("--ndk-bin", type=Path, help="NDK llvm bin folder (clang, ld.lld, llvm-objcopy, llvm-nm)")
    ap.add_argument("--build-tools", type=Path, help="Android build-tools folder (zipalign, apksigner)")
    ap.add_argument("--keystore", type=Path, help="debug keystore (alias androiddebugkey, password android)")
    a = ap.parse_args(argv)
    SRC_APK = a.apk or SRC_APK
    if a.out:
        OUT_DIR = a.out
    OUT_APK, CLIENT_APK, CLIENT_SIGNED, PATCH_DATA = (OUT_DIR / p.name for p in (OUT_APK, CLIENT_APK, CLIENT_SIGNED, PATCH_DATA))
    NDK = a.ndk_bin or NDK
    BUILD_TOOLS = a.build_tools or BUILD_TOOLS
    DEBUG_KEYSTORE = a.keystore or DEBUG_KEYSTORE
    off = {w.strip() for w in a.without.split(",") if w.strip()}
    unknown = off - set(FEATURE_NAMES)
    if unknown:
        ap.error(f"unknown feature(s): {', '.join(sorted(unknown))} (known: {', '.join(FEATURE_NAMES)})")
    ENABLED = set(FEATURE_NAMES) - off
    ABI = a.abi


if __name__ == "__main__":
    configure(sys.argv[1:])
    sys.exit(main())
