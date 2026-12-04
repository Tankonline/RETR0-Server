"""Project RETR0 - APK patcher window: pick your own Real Racing 3 14.0.1 APK, press Build, get the RETR0 client.

    python retr0_patcher_gui.py          (Python 3.10+ with tkinter, which the python.org installer includes)

A front end for retr0_patcher.py (same folder): "Check tools" runs `retr0_patcher.py check`, "Build" runs
`retr0_patcher.py build`, and their output appears in the window. Your APK is only read.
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


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("RETR0 APK patcher")
        self.geometry("860x560")
        self.minsize(640, 420)
        self.lines: queue.Queue = queue.Queue()
        self.proc = None
        self.apk = tk.StringVar()
        self.out = tk.StringVar(value=str(Path.home() / "RETR0 client"))
        self.lan = tk.BooleanVar(value=True)

        top = ttk.Frame(self, padding=10)
        top.pack(fill="x")
        ttk.Label(top, text="Your RR3 14.0.1 APK").grid(row=0, column=0, sticky="w")
        ttk.Entry(top, textvariable=self.apk).grid(row=0, column=1, sticky="ew", padx=6)
        ttk.Button(top, text="Browse…", command=self.pick_apk).grid(row=0, column=2)
        ttk.Label(top, text="Output folder").grid(row=1, column=0, sticky="w", pady=(6, 0))
        ttk.Entry(top, textvariable=self.out).grid(row=1, column=1, sticky="ew", padx=6, pady=(6, 0))
        ttk.Button(top, text="Browse…", command=self.pick_out).grid(row=1, column=2, pady=(6, 0))
        ttk.Checkbutton(top, text="Also build the LAN client (RETR0 link: finds a RETR0 server on your network)",
                        variable=self.lan).grid(row=2, column=1, sticky="w", pady=(6, 0))
        top.columnconfigure(1, weight=1)

        bar = ttk.Frame(self, padding=(10, 0))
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
        self.log = tk.Text(box, wrap="none", font=("Consolas", 9), state="disabled")
        sy = ttk.Scrollbar(box, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=sy.set)
        self.log.pack(side="left", fill="both", expand=True)
        sy.pack(side="right", fill="y")
        self.log.tag_configure("err", foreground="#c0392b")
        self.log.tag_configure("ok", foreground="#1e8449")
        self.write("Pick your own Real Racing 3 14.0.1 APK and an output folder, then Check tools and Build.\n"
                   "Nothing is downloaded or sent anywhere; your APK is only read.\n")
        self.after(100, self.pump)

    def pick_apk(self):
        p = filedialog.askopenfilename(title="Your Real Racing 3 14.0.1 APK", filetypes=[("APK", "*.apk"), ("All", "*.*")])
        if p:
            self.apk.set(p)

    def pick_out(self):
        p = filedialog.askdirectory(title="Output folder")
        if p:
            self.out.set(p)

    def open_out(self):
        out = Path(self.out.get())
        if out.is_dir():
            os.startfile(str(out)) if hasattr(os, "startfile") else subprocess.Popen(["xdg-open", str(out)])
        else:
            messagebox.showinfo("RETR0 APK patcher", "The output folder does not exist yet.")

    def write(self, text: str):
        tag = "err" if text.startswith("!") or " MISS " in text else ("ok" if text.startswith(("Done", "Ready")) else None)
        self.log.configure(state="normal")
        self.log.insert("end", text, tag)
        self.log.see("end")
        self.log.configure(state="disabled")

    def start(self, args: list[str], title: str):
        if self.proc:
            return
        self.write(f"\n> {title}\n")
        self.btn_check.state(["disabled"])
        self.btn_build.state(["disabled"])
        self.status.configure(text=title + "…")
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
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
        if not self.apk.get() or not self.out.get():
            messagebox.showwarning("RETR0 APK patcher", "Choose your APK and an output folder first.")
            return
        args = ["build", "--apk", self.apk.get(), "--out", self.out.get()] + ([] if self.lan.get() else ["--no-lan"])
        self.start(args, "Build")


if __name__ == "__main__":
    App().mainloop()
