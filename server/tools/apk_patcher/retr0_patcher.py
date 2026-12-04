"""Project RETR0 - APK patcher: build the RETR0 client from YOUR OWN copy of Real Racing 3 14.0.1.

    python retr0_patcher.py check [--apk <rr3.apk>]
    python retr0_patcher.py build --apk <rr3.apk> --out <folder> [--no-lan] [--copy-to <folder>]
                                  [--without f1,f2] [--abi both|arm64|armv7] [--server IPv4[:port]]
                                  [--signed debug|none|own [--keystore <file> --ks-alias <alias>]]
    python retr0_patcher.py features          (the optional features and their defaults)

Options (defaults give the standard build, byte-identical to builds made before options existed):
  --without   leave features out: level4_fix, time_trials, multiplayer, race_teams, store_available,
              unlimited_drive (see `features`). The server redirect, store grants and player name are always applied.
  --abi       keep both game libraries (default), only arm64 (64-bit devices) or only armv7 (32-bit devices).
  --server    build a fixed server address into the LAN client (no discovery; files/retr0_server.txt on the device
              still overrides it). IPv4 address with an optional port, e.g. 203.0.113.5 or 203.0.113.5:8780.
  --signed    the _signed copies: debug key (default), none, or own (your keystore; its password is read from the
              RETR0_KS_PASS environment variable, never from the command line).

check  lists the build tools it found (JDK, Android SDK build-tools + platform, NDK, apktool, debug keystore) and,
       with --apk, whether that file is the RR3 14.0.1 APK the patches are made for.
build  1. store_grant_patch/build_patch.py: native patches (store grants, server redirect, Time Trial, multiplayer,
          Race Teams and level-4 fixes) -> rr3_14.0.1_retr0_client.apk (+ _signed)
       2. retr0_link/build_link.py (unless --no-lan): adds the RETR0 link (finds a RETR0 server on the network or a
          set address) -> rr3_14.0.1_retr0_lan_client.apk (+ _signed)
       --copy-to also copies the built APKs into a folder (e.g. the server's client\\apk), keeping the old ones
       in <folder>\\before_<time>\\ first.
Your APK is only read. Nothing is downloaded and nothing is sent anywhere. Used by the RETR0 Server control panel
(APK patcher page) and by retr0_patcher_gui.py. The scripts it runs must sit next to this folder:
../store_grant_patch/build_patch.py and ../retr0_link/build_link.py (the layout of the project, the server
package's tools folder and the RETR0-Client repository).
Windows only for now: the build scripts call zipalign.exe, apksigner.bat and d8.bat.
"""
import argparse
import glob
import hashlib
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
BUILD_PATCH = HERE.parent / "store_grant_patch" / "build_patch.py"
BUILD_LINK = HERE.parent / "retr0_link" / "build_link.py"
# every source the two build scripts read (checked up front, so a missing file is reported before a build starts)
PATCH_FILES = [BUILD_PATCH] + [BUILD_PATCH.parent / n for n in (
    "store_grant_patch.S", "retr0_redirect.c", "cave.ld", "store_grant_patch32.S", "cave32.ld")] + [BUILD_LINK] + [
    BUILD_LINK.parent / "src" / "com" / "retr0" / n for n in ("Redirect.java", "Link.java", "Catalog.java")]
ORIGINAL_SHAS = {   # RR3 14.0.1; the second is the same APK as installed on a device (only the signing block differs)
    "dcfe3788004444bd69e2fb839c18a973b488e94f46f1b818b6c005afdcad1d5f",
    "eb38c10386ddbba2cb121ed3867822623f6b82df86e962e003667d4fac404e3d",
}
OUTPUTS = ["rr3_14.0.1_retr0_client.apk", "rr3_14.0.1_retr0_client_signed.apk",
           "rr3_14.0.1_retr0_lan_client.apk", "rr3_14.0.1_retr0_lan_client_signed.apk"]


def features() -> list:
    """(name, title, default) from build_patch.py, the one place the features are defined."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("retr0_build_patch", BUILD_PATCH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return list(mod.FEATURES)


def check_server(s: str) -> str:
    """Same rule as build_link.py: IPv4 with an optional port (the link does no name lookups)."""
    import re
    m = re.fullmatch(r"(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?::(\d{1,5}))?", s.strip())
    if not m or any(int(o) > 255 for o in m.groups()[:4]) or (m.group(5) and not 1 <= int(m.group(5)) <= 65535):
        raise ValueError(f"server address must be an IPv4 address with an optional :port, e.g. 203.0.113.5:8780 "
                         f"(got {s!r})")
    return s.strip()


def say(msg: str) -> None:
    print(msg, flush=True)


def _ver(p: Path) -> tuple:
    out = []
    for part in p.name.replace("-", ".").split("."):
        out.append(int(part) if part.isdigit() else 0)
    return tuple(out)


def _newest(paths) -> Path | None:
    paths = [Path(p) for p in paths]
    return max(paths, key=_ver) if paths else None


def find_jdk() -> Path | None:
    """A JDK bin folder with javac, java and keytool (JAVA_HOME, PATH, then the usual install folders)."""
    cands = []
    if os.environ.get("JAVA_HOME"):
        cands.append(Path(os.environ["JAVA_HOME"]) / "bin")
    w = shutil.which("javac")
    if w:
        cands.append(Path(w).resolve().parent)
    for pat in (r"C:\Program Files\Eclipse Adoptium\*\bin", r"C:\Program Files\Java\*\bin",
                r"C:\Program Files\Microsoft\jdk-*\bin", r"C:\Program Files\Android\Android Studio\jbr\bin"):
        cands += sorted((Path(p) for p in glob.glob(pat)), key=lambda p: _ver(p.parent), reverse=True)
    for c in cands:
        if (c / "javac.exe").exists() or (c / "javac").exists():
            return c
    return None


def find_sdk() -> Path | None:
    for k in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        if os.environ.get(k) and Path(os.environ[k]).is_dir():
            return Path(os.environ[k])
    p = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Android" / "Sdk"
    return p if p.is_dir() else None


def find_tools(apktool_arg: Path | None = None) -> dict:
    sdk = find_sdk()
    t = {"jdk": find_jdk(), "sdk": sdk, "build_tools": None, "android_jar": None, "ndk_bin": None,
         "apktool": None, "keystore": Path.home() / ".android" / "debug.keystore"}
    if sdk:
        t["build_tools"] = _newest(p for p in glob.glob(str(sdk / "build-tools" / "*"))
                                   if (Path(p) / "zipalign.exe").exists() and (Path(p) / "apksigner.bat").exists()
                                   and (Path(p) / "d8.bat").exists())
        jars = [p for p in glob.glob(str(sdk / "platforms" / "android-*" / "android.jar"))
                if Path(p).parent.name.split("-")[-1].isdigit() and int(Path(p).parent.name.split("-")[-1]) >= 26]
        t["android_jar"] = Path(max(jars, key=lambda p: int(Path(p).parent.name.split("-")[-1]))) if jars else None
        ndks = [p for p in glob.glob(str(sdk / "ndk" / "*" / "toolchains" / "llvm" / "prebuilt" / "windows-x86_64" / "bin"))
                if (Path(p) / "clang.exe").exists()]
        t["ndk_bin"] = _newest(Path(p).parents[4] for p in ndks)
        if t["ndk_bin"]:
            t["ndk_bin"] = t["ndk_bin"] / "toolchains" / "llvm" / "prebuilt" / "windows-x86_64" / "bin"
    jars = []
    if apktool_arg:
        jars.append(apktool_arg)
    for pat in (str(HERE / "apktool*.jar"), r"C:\tools\APKTool\apktool*.jar", r"C:\tools\apktool*.jar",
                str(Path.home() / "apktool*.jar")):
        jars += sorted((Path(p) for p in glob.glob(pat)), reverse=True)
    t["apktool"] = next((j for j in jars if j.is_file()), None)
    return t


HELP = {
    "jdk": "install a JDK 17 or newer (e.g. Eclipse Temurin) or set JAVA_HOME",
    "sdk": "install the Android SDK (Android Studio, or the command-line tools) or set ANDROID_HOME",
    "build_tools": "Android SDK build-tools (sdkmanager \"build-tools;36.0.0\")",
    "android_jar": "an Android platform, API 26 or newer (sdkmanager \"platforms;android-35\")",
    "ndk_bin": "the Android NDK (sdkmanager \"ndk;28.2.13676358\")",
    "apktool": "apktool .jar (https://apktool.org) in C:\\tools\\APKTool\\ or next to this script, or --apktool",
    "keystore": "a debug keystore; build makes one with the JDK's keytool if it is missing",
}
NAMES = {"jdk": "JDK (javac, java, keytool)", "sdk": "Android SDK", "build_tools": "SDK build-tools",
         "android_jar": "Android platform (android.jar)", "ndk_bin": "Android NDK (clang)", "apktool": "apktool",
         "keystore": "Debug keystore"}


def report(t: dict, need_lan: bool = True) -> list[str]:
    """Print every tool; return the keys that are missing (the keystore only counts if no JDK can make one)."""
    missing = []
    for k in ("jdk", "sdk", "build_tools", "android_jar", "ndk_bin", "apktool", "keystore"):
        v = t[k]
        ok = v is not None and Path(v).exists()
        if k in ("android_jar", "apktool") and not need_lan:
            say(f"  {'OK  ' if ok else '--  '} {NAMES[k]:32} {v if ok else '(only for the LAN client)'}")
            continue
        if k == "keystore" and not ok:
            say(f"  --   {NAMES[k]:32} not found; {'it will be made at build time' if t['jdk'] else HELP[k]}")
            if not t["jdk"]:
                missing.append(k)
            continue
        say(f"  {'OK  ' if ok else 'MISS'} {NAMES[k]:32} {v if ok else HELP[k]}")
        if not ok:
            missing.append(k)
    return missing


def check_apk(apk: Path) -> bool:
    if not apk.is_file():
        say(f"  MISS RR3 APK                          {apk} does not exist")
        return False
    h = hashlib.sha256(apk.read_bytes()).hexdigest()
    ok = h in ORIGINAL_SHAS
    say(f"  {'OK  ' if ok else 'MISS'} RR3 APK                          {apk} "
        f"({'Real Racing 3 14.0.1' if ok else 'not the RR3 14.0.1 APK these patches are made for'})")
    return ok


def run(cmd: list, env: dict) -> None:
    say("> " + " ".join(str(c) for c in cmd)[:240])
    r = subprocess.run([str(c) for c in cmd], env=env)
    if r.returncode != 0:
        raise SystemExit(f"! step failed (exit {r.returncode}): {Path(str(cmd[1])).name}")


def make_keystore(t: dict, env: dict) -> None:
    ks = t["keystore"]
    if ks.exists():
        return
    ks.parent.mkdir(parents=True, exist_ok=True)
    say(f"Making a debug keystore at {ks} (alias androiddebugkey, password android, as Android Studio does)")
    run([t["jdk"] / "keytool", "-genkeypair", "-keystore", ks, "-storepass", "android", "-alias", "androiddebugkey",
         "-keypass", "android", "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000",
         "-dname", "CN=Android Debug,O=Android,C=US"], env)


def copy_out(out: Path, dest: Path, names: list) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    keep = dest / ("before_" + time.strftime("%Y%m%d_%H%M%S"))
    for name in names:
        src = out / name
        old = dest / name
        if old.exists():
            keep.mkdir(exist_ok=True)
            shutil.move(str(old), str(keep / name))
        shutil.copyfile(src, dest / name)
        say(f"copied {name} -> {dest}")
    if keep.exists():
        say(f"previous APKs kept in {keep}")


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    ap = argparse.ArgumentParser(description="Build the RETR0 client from your own RR3 14.0.1 APK.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="list the build tools and check an APK")
    c.add_argument("--apk", type=Path)
    c.add_argument("--apktool", type=Path)
    b = sub.add_parser("build", help="build the RETR0 client APKs")
    b.add_argument("--apk", type=Path, required=True, help="your original Real Racing 3 14.0.1 APK (only read)")
    b.add_argument("--out", type=Path, required=True, help="output folder")
    b.add_argument("--no-lan", action="store_true", help="skip the LAN client (RETR0 link); needs no apktool")
    b.add_argument("--copy-to", type=Path, help="also copy the built APKs here (old ones kept)")
    b.add_argument("--apktool", type=Path)
    b.add_argument("--without", default="", help="comma-separated features to leave out (see the features command)")
    b.add_argument("--abi", choices=("both", "arm64", "armv7"), default="both",
                   help="game libraries to keep: both (default), arm64 (64-bit devices), armv7 (32-bit devices)")
    b.add_argument("--server", help="fixed server address for the LAN client: IPv4[:port] (default: discovery)")
    b.add_argument("--signed", choices=("debug", "none", "own"), default="debug",
                   help="the _signed copies: debug key (default), none, or own keystore (password in RETR0_KS_PASS)")
    b.add_argument("--keystore", type=Path, help="with --signed own: your keystore file")
    b.add_argument("--ks-alias", help="with --signed own: the key alias in your keystore")
    sub.add_parser("features", help="list the optional features and their defaults")
    a = ap.parse_args()

    if a.cmd == "features":
        for name, title, default in features():
            say(f"{name:16} {'on ' if default else 'off'}  {title}")
        return 0
    if a.cmd == "build":
        known = [f[0] for f in features()]
        off = [w.strip() for w in a.without.split(",") if w.strip()]
        bad = [w for w in off if w not in known]
        if bad:
            say(f"! unknown feature(s): {', '.join(bad)}; known: {', '.join(known)}")
            return 2
        a.without = ",".join(off)
        if a.server:
            if a.no_lan:
                say("! --server is built into the LAN client; leave out --no-lan")
                return 2
            try:
                a.server = check_server(a.server)
            except ValueError as e:
                say(f"! {e}")
                return 2
        if a.signed == "own":
            if not (a.keystore and a.keystore.is_file() and a.ks_alias):
                say("! --signed own needs --keystore <existing file> and --ks-alias")
                return 2
            if not os.environ.get("RETR0_KS_PASS"):
                say("! --signed own: set the keystore password in the RETR0_KS_PASS environment variable")
                return 2

    t = find_tools(a.apktool)
    lan = a.cmd == "check" or not a.no_lan
    say("RETR0 APK patcher - build tools:")
    missing = report(t, need_lan=lan)
    apk_ok = True
    if a.apk:
        apk_ok = check_apk(a.apk)
    for s in PATCH_FILES:
        if not s.exists():
            say(f"  MISS patch source                     {s}")
            missing.append(str(s))
    if a.cmd == "check":
        say("Ready to build." if not missing and apk_ok else "Not ready: install or fix the items marked MISS.")
        return 0 if not missing and apk_ok else 1
    if missing or not apk_ok:
        say("! Not building: install or fix the items marked MISS first.")
        return 1
    if a.out.resolve() == a.apk.resolve().parent and any((a.out / n).resolve() == a.apk.resolve() for n in OUTPUTS):
        say("! The output folder would overwrite your APK; choose another folder.")
        return 1

    env = dict(os.environ)
    env["PATH"] = str(t["jdk"]) + os.pathsep + env.get("PATH", "")   # build_link.py runs javac / java from PATH
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    a.out.mkdir(parents=True, exist_ok=True)
    make_keystore(t, env)
    py = sys.executable
    off = [w for w in a.without.split(",") if w]
    say("")
    say("Options: features " + ", ".join(n + (" (off)" if n in off else "") for n, _, _ in features())
        + f"; CPUs {a.abi}; server {a.server or ('discovery' if lan else '-')}; signed copies {a.signed}")
    started = time.time() - 2
    say("")
    say("Step 1/2: native patches (server redirect and store grants, plus the selected features)")
    cmd = [py, "-u", BUILD_PATCH, "--apk", a.apk, "--out", a.out, "--ndk-bin", t["ndk_bin"],
           "--build-tools", t["build_tools"], "--keystore", t["keystore"]]
    if off:
        cmd += ["--without", a.without]
    if a.abi != "both":
        cmd += ["--abi", a.abi]
    run(cmd, env)
    if lan:
        say("")
        say("Step 2/2: RETR0 link (LAN client)" + (f", server {a.server} built in" if a.server else ""))
        cmd = [py, "-u", BUILD_LINK, "--apk", a.apk, "--base", a.out / OUTPUTS[0], "--out", a.out,
               "--apktool", t["apktool"], "--build-tools", t["build_tools"], "--android-jar", t["android_jar"],
               "--keystore", t["keystore"]]
        if a.server:
            cmd += ["--server", a.server]
        run(cmd, env)
    built = [n for n in OUTPUTS if (a.out / n).exists() and (a.out / n).stat().st_mtime >= started]
    signed = [n for n in built if n.endswith("_signed.apk")]
    if a.signed == "none":
        for n in signed:
            (a.out / n).unlink()
            idsig = a.out / (n + ".idsig")          # apksigner's v4 signature file next to it
            if idsig.exists():
                idsig.unlink()
        built = [n for n in built if n not in signed]
        say("Signed copies removed (--signed none).")
    elif a.signed == "own":
        say("")
        say(f"Signing the _signed copies with your keystore ({a.keystore.name}, alias {a.ks_alias})")
        for n in signed:
            run([t["build_tools"] / "apksigner.bat", "sign", "--ks", a.keystore, "--ks-key-alias", a.ks_alias,
                 "--ks-pass", "env:RETR0_KS_PASS", "--key-pass", "env:RETR0_KS_PASS",
                 "--out", a.out / n, a.out / n.replace("_signed.apk", ".apk")], env)
            run([t["build_tools"] / "apksigner.bat", "verify", a.out / n], env)
    say("")
    say("Built:")
    for name in built:
        say(f"  {name:42} {(a.out / name).stat().st_size:>12,} bytes")
    say("The _signed APKs install on any device (new install). The others replace an installed copy in place on a "
        "rooted device (keeps the game's data), as client.ps1 / phone.ps1 do.")
    if a.copy_to:
        copy_out(a.out, a.copy_to, built)
    say("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
