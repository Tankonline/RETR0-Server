"""Project RETR0 - APK patcher window: pick your own Real Racing 3 14.0.1 APK, choose options, press Build.

    python retr0_patcher_gui.py          (Python 3.10+ with tkinter, which the python.org installer includes)

A front end for retr0_patcher.py (same folder): "Check tools" runs `retr0_patcher.py check`, "Build" runs
`retr0_patcher.py build` with the options chosen here, and their output appears in the window. Your APK is only read.
The defaults give the standard RETR0 client. A keystore password typed here is passed to the build only through the
RETR0_KS_PASS environment variable of that one run; it is not saved.
"""
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

HERE = Path(__file__).resolve().parent
PATCHER = HERE / "retr0_patcher.py"
sys.path.insert(0, str(HERE))
import retr0_patcher  # noqa: E402  (features() and check_server(), shared with the command line)

ABIS = [("Both (64-bit and 32-bit devices)", "both"), ("64-bit devices only (arm64)", "arm64"),
        ("32-bit devices only (armv7)", "armv7")]
SIGNED = [("Debug key (installs on any device)", "debug"), ("None (in-place swap copies only)", "none"),
          ("My own keystore", "own")]


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("RETR0 APK patcher")
        self.geometry("900x760")
        self.minsize(700, 620)
        self.lines: queue.Queue = queue.Queue()
        self.proc = None
        self.apk = tk.StringVar()
        self.out = tk.StringVar(value=str(Path.home() / "RETR0 client"))
        self.lan = tk.BooleanVar(value=True)
        try:
            self.features = retr0_patcher.features()
        except Exception as e:                       # build_patch.py missing: Check tools reports it
            self.features = []
            self.after(200, lambda: self.write(f"! could not read the feature list: {e}\n"))
        self.feat = {n: tk.BooleanVar(value=d) for n, _, d in self.features}
        self.abi = tk.StringVar(value=ABIS[0][0])
        self.server = tk.StringVar()
        self.signed = tk.StringVar(value=SIGNED[0][0])
        self.ks = tk.StringVar()
        self.alias = tk.StringVar()
        self.ks_pass = tk.StringVar()

        top = ttk.Frame(self, padding=10)
        top.pack(fill="x")
        ttk.Label(top, text="Your RR3 14.0.1 APK").grid(row=0, column=0, sticky="w")
        ttk.Entry(top, textvariable=self.apk).grid(row=0, column=1, sticky="ew", padx=6)
        ttk.Button(top, text="Browse…", command=self.pick_apk).grid(row=0, column=2)
        ttk.Label(top, text="Output folder").grid(row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Entry(top, textvariable=self.out).grid(row=1, column=1, sticky="ew", padx=6, pady=(6, 0))
        ttk.Button(top, text="Browse…", command=self.pick_out).grid(row=1, column=2, pady=(6, 0))
        top.columnconfigure(1, weight=1)

        opt = ttk.LabelFrame(self, text="Options (the defaults give the standard RETR0 client)", padding=10)
        opt.pack(fill="x", padx=10)
        ttk.Label(opt, text="Always applied: server redirect, store grants (nothing is sent to Google Play), "
                            "player name.", foreground="#555").grid(row=0, column=0, columnspan=4, sticky="w")
        r = 1
        for name, title, _ in self.features:
            ttk.Checkbutton(opt, text=title, variable=self.feat[name]).grid(row=r, column=0, columnspan=4, sticky="w")
            r += 1
        ttk.Separator(opt).grid(row=r, column=0, columnspan=4, sticky="ew", pady=6)
        r += 1
        ttk.Label(opt, text="Devices").grid(row=r, column=0, sticky="w")
        ttk.Combobox(opt, textvariable=self.abi, values=[a for a, _ in ABIS], state="readonly",
                     width=34).grid(row=r, column=1, sticky="w", padx=6)
        r += 1
        ttk.Checkbutton(opt, text="Also build the LAN client (RETR0 link: connects over Wi-Fi)",
                        variable=self.lan, command=self.sync).grid(row=r, column=0, columnspan=4, sticky="w", pady=(4, 0))
        r += 1
        ttk.Label(opt, text="Server address").grid(row=r, column=0, sticky="w")
        self.server_entry = ttk.Entry(opt, textvariable=self.server, width=24)
        self.server_entry.grid(row=r, column=1, sticky="w", padx=6)
        ttk.Label(opt, text="empty = find the server on your network; or an IPv4 address[:port], e.g. 203.0.113.5",
                  foreground="#555").grid(row=r, column=2, columnspan=2, sticky="w")
        r += 1
        ttk.Label(opt, text="Signed copies").grid(row=r, column=0, sticky="w", pady=(4, 0))
        sc = ttk.Combobox(opt, textvariable=self.signed, values=[s for s, _ in SIGNED], state="readonly", width=34)
        sc.grid(row=r, column=1, sticky="w", padx=6, pady=(4, 0))
        sc.bind("<<ComboboxSelected>>", lambda e: self.sync())
        r += 1
        self.own = ttk.Frame(opt)
        self.own.grid(row=r, column=0, columnspan=4, sticky="ew", pady=(4, 0))
        ttk.Label(self.own, text="Keystore").pack(side="left")
        ttk.Entry(self.own, textvariable=self.ks, width=34).pack(side="left", padx=4)
        ttk.Button(self.own, text="Browse…", command=self.pick_ks).pack(side="left")
        ttk.Label(self.own, text="  Alias").pack(side="left")
        ttk.Entry(self.own, textvariable=self.alias, width=14).pack(side="left", padx=4)
        ttk.Label(self.own, text="  Password").pack(side="left")
        ttk.Entry(self.own, textvariable=self.ks_pass, show="•", width=14).pack(side="left", padx=4)
        ttk.Button(opt, text="Reset to defaults", command=self.reset).grid(row=r + 1, column=0, sticky="w", pady=(8, 0))

        bar = ttk.Frame(self, padding=(10, 8, 10, 0))
        bar.pack(fill="x")
        self.btn_check = ttk.Button(bar, text="Check tools", command=self.check)
        self.btn_check.pack(side="left")
        self.btn_build = ttk.Button(bar, text="Build", command=self.build)
        self.btn_build.pack(side="left", padx=6)
        ttk.Button(bar, text="Open output folder", command=self.open_out).pack(side="left")
        self.status = ttk.Label(bar, text="")
        self.status.pack(side="right")

        box = ttk.Frame(self, padding=10)
        box.pack(fill="both", expand=True)
        self.log = tk.Text(box, wrap="none", font=("Consolas", 9), state="disabled", height=10)
        sy = ttk.Scrollbar(box, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=sy.set)
        self.log.pack(side="left", fill="both", expand=True)
        sy.pack(side="right", fill="y")
        self.log.tag_configure("err", foreground="#c0392b")
        self.log.tag_configure("ok", foreground="#1e8449")
        self.write("Pick your own Real Racing 3 14.0.1 APK and an output folder, then Check tools and Build.\n"
                   "Nothing is downloaded or sent anywhere; your APK is only read.\n")
        self.sync()
        self.after(100, self.pump)

    # --- options -------------------------------------------------------------------------------------------------
    def value(self, pairs, label):
        return dict(pairs)[label]

    def sync(self):
        self.server_entry.state(["!disabled"] if self.lan.get() else ["disabled"])
        if self.value(SIGNED, self.signed.get()) == "own":
            self.own.grid()
        else:
            self.own.grid_remove()

    def reset(self):
        for n, _, d in self.features:
            self.feat[n].set(d)
        self.abi.set(ABIS[0][0])
        self.lan.set(True)
        self.server.set("")
        self.signed.set(SIGNED[0][0])
        self.sync()

    def build_args(self):
        """The retr0_patcher.py build arguments, or None after telling the user what is wrong."""
        if not self.apk.get() or not self.out.get():
            messagebox.showwarning("RETR0 APK patcher", "Choose your APK and an output folder first.")
            return None
        args = ["build", "--apk", self.apk.get(), "--out", self.out.get()]
        if not self.lan.get():
            args.append("--no-lan")
        off = [n for n, _, _ in self.features if not self.feat[n].get()]
        if off:
            args += ["--without", ",".join(off)]
        abi = self.value(ABIS, self.abi.get())
        if abi != "both":
            args += ["--abi", abi]
        if self.lan.get() and self.server.get().strip():
            try:
                args += ["--server", retr0_patcher.check_server(self.server.get())]
            except ValueError as e:
                messagebox.showwarning("RETR0 APK patcher", str(e))
                return None
        signed = self.value(SIGNED, self.signed.get())
        if signed != "debug":
            args += ["--signed", signed]
        if signed == "own":
            if not (Path(self.ks.get()).is_file() and self.alias.get().strip() and self.ks_pass.get()):
                messagebox.showwarning("RETR0 APK patcher", "Choose your keystore file and enter its alias and password.")
                return None
            args += ["--keystore", self.ks.get(), "--ks-alias", self.alias.get().strip()]
        return args

    # --- files ---------------------------------------------------------------------------------------------------
    def pick_apk(self):
        p = filedialog.askopenfilename(title="Your Real Racing 3 14.0.1 APK", filetypes=[("APK", "*.apk"), ("All", "*.*")])
        if p:
            self.apk.set(p)

    def pick_out(self):
        p = filedialog.askdirectory(title="Output folder")
        if p:
            self.out.set(p)

    def pick_ks(self):
        p = filedialog.askopenfilename(title="Your keystore", filetypes=[("Keystore", "*.jks *.keystore *.p12"), ("All", "*.*")])
        if p:
            self.ks.set(p)

    def open_out(self):
        out = Path(self.out.get())
        if out.is_dir():
            os.startfile(str(out)) if hasattr(os, "startfile") else subprocess.Popen(["xdg-open", str(out)])
        else:
            messagebox.showinfo("RETR0 APK patcher", "The output folder does not exist yet.")

    # --- running -------------------------------------------------------------------------------------------------
    def write(self, text: str):
        tag = "err" if text.startswith("!") or " MISS " in text else ("ok" if text.startswith(("Done", "Ready")) else None)
        self.log.configure(state="normal")
        self.log.insert("end", text, tag)
        self.log.see("end")
        self.log.configure(state="disabled")

    def start(self, args: list, title: str):
        if self.proc:
            return
        self.write(f"\n> {title}\n")
        self.btn_check.state(["disabled"])
        self.btn_build.state(["disabled"])
        self.status.configure(text=title + "…")
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        if "--signed" in args and args[args.index("--signed") + 1] == "own":
            env["RETR0_KS_PASS"] = self.ks_pass.get()
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen([sys.executable, "-u", str(PATCHER)] + args, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                                     env=env, creationflags=flags)

        def reader(p):
            for line in p.stdout:
                self.lines.put(line)
            self.lines.put(("exit", p.wait(), title))
        threading.Thread(target=reader, args=(self.proc,), daemon=True).start()

    def pump(self):
        try:
            while True:
                item = self.lines.get_nowait()
                if isinstance(item, tuple):
                    _, code, title = item
                    self.proc = None
                    self.btn_check.state(["!disabled"])
                    self.btn_build.state(["!disabled"])
                    self.status.configure(text=f"{title}: {'done' if code == 0 else 'failed (exit %d)' % code}")
                    self.write(f"< {title} finished (exit {code})\n")
                else:
                    self.write(item)
        except queue.Empty:
            pass
        self.after(100, self.pump)

    def check(self):
        args = ["check"] + (["--apk", self.apk.get()] if self.apk.get() else [])
        self.start(args, "Check tools")

    def build(self):
        args = self.build_args()
        if args:
            self.start(args, "Build")


if __name__ == "__main__":
    App().mainloop()
