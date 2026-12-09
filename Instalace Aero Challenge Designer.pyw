"""Instalace Aero Challenge Designer – okno bez konzole (jen standardní knihovna Pythonu).

Dvojklik na soubor:
  1. zkontroluje Git (chybí-li, nabídne instalaci přes winget),
  2. zkontroluje Python (tenhle, který instalaci spustil – aspoň 3.10),
  3. stáhne aplikaci z GitHubu do nové podsložky "Aero Challenge Designer" (nic stávajícího nepřepisuje;
     leží-li soubor přímo ve stažené aplikaci, jen ji doplní),
  4. založí prostředí .venv a nainstaluje knihovny,
  5. vytvoří zástupce s ikonou (složka aplikace, plocha, nabídka Start).
Opakované spuštění jen ověří a doinstaluje, co chybí.
"""
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import webbrowser

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

REPO = "https://github.com/jirkajirka6565/aero-challenge-designer.git"
REPO_WEB = "https://github.com/jirkajirka6565/aero-challenge-designer"
APPNAME = "Aero Challenge Designer"
HERE = os.path.dirname(os.path.abspath(__file__))
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

BG, PANEL, LINE, TEXT, MUTED, DIM = "#0B0D0B", "#111511", "#232B24", "#E3E9E3", "#A2AEA2", "#8A968A"
ACC, AMBER, RED = "#5CD88E", "#E2B14A", "#E2574C"
FONT = ("Segoe UI", 10)

STEPS = ["Git", "Python", "Aplikace z GitHubu", "Knihovny", "Zástupci s ikonou"]


# ------------------------------------------------------------------ pomocné funkce
def find_git():
    found = shutil.which("git")
    if found:
        return found
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")):
        p = os.path.join(base or "", "Git", "cmd", "git.exe")
        if base and os.path.isfile(p):
            return p
    return None


def base_python():
    """python.exe (ne pythonw.exe) toho Pythonu, který instalaci spustil."""
    d, name = os.path.split(sys.executable)
    if name.lower() == "pythonw.exe" and os.path.isfile(os.path.join(d, "python.exe")):
        return os.path.join(d, "python.exe")
    return sys.executable


def is_repo(d):
    return os.path.isdir(os.path.join(d, ".git"))


def default_dest():
    if is_repo(HERE):
        return HERE
    return os.path.join(HERE, APPNAME)


class Cancelled(Exception):
    pass


# ------------------------------------------------------------------ okno
class Installer(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Instalace – " + APPNAME)
        self.configure(bg=BG)
        self.k = max(1.0, self.winfo_fpixels("1i") / 96.0)        # měřítko obrazovky (125 %, 150 %…)
        self.geometry("%dx%d" % (760 * self.k, 640 * self.k))
        self.minsize(int(640 * self.k), int(560 * self.k))
        ico = os.path.join(HERE, "aero_designer", "resources", "app.ico")
        if os.path.isfile(ico):
            try:
                self.iconbitmap(ico)
            except tk.TclError:
                pass
        self.q = queue.Queue()
        self.dest = default_dest()
        self.worker = None
        self.done = False
        self._style()
        self._build()
        self.after(80, self._poll)

    def _style(self):
        st = ttk.Style(self)
        st.theme_use("clam")
        st.configure("Acc.Horizontal.TProgressbar", troughcolor=PANEL, background=ACC, bordercolor=LINE,
                     lightcolor=ACC, darkcolor=ACC)

    def _button(self, parent, text, cmd, primary=False):
        b = tk.Button(parent, text=text, command=cmd, font=(FONT[0], 10, "bold" if primary else "normal"),
                      bg=ACC if primary else PANEL, fg="#06120A" if primary else TEXT,
                      activebackground="#7BE3A6" if primary else LINE, activeforeground="#06120A" if primary else TEXT,
                      relief="flat", bd=0, padx=16, pady=7, cursor="hand2", highlightthickness=0,
                      disabledforeground=DIM)
        return b

    def _build(self):
        top = tk.Frame(self, bg=BG)
        top.pack(fill="x", padx=22, pady=(18, 6))
        tk.Label(top, text=APPNAME, font=(FONT[0], 17, "bold"), fg=TEXT, bg=BG).pack(anchor="w")
        tk.Label(top, text="Instalace a aktualizace aplikace pro ŠKODA Aero Challenge", font=FONT, fg=MUTED,
                 bg=BG).pack(anchor="w")

        row = tk.Frame(self, bg=PANEL, highlightthickness=1, highlightbackground=LINE)
        row.pack(fill="x", padx=22, pady=(10, 8))
        tk.Label(row, text="Složka aplikace", font=(FONT[0], 9), fg=DIM, bg=PANEL).pack(anchor="w", padx=12,
                                                                                      pady=(8, 0))
        r2 = tk.Frame(row, bg=PANEL)
        r2.pack(fill="x", padx=12, pady=(2, 10))
        self.change_btn = self._button(r2, "Změnit…", self.change_dest)
        self.change_btn.pack(side="right", padx=(10, 0))
        self.dest_lbl = tk.Label(r2, text=self.dest, font=FONT, fg=TEXT, bg=PANEL, anchor="w", justify="left",
                                 wraplength=int(560 * self.k))
        self.dest_lbl.pack(side="left", fill="x", expand=True)
        if is_repo(HERE):
            self.change_btn.configure(state="disabled")

        steps = tk.Frame(self, bg=BG)
        steps.pack(fill="x", padx=22, pady=(4, 6))
        self.step_icons, self.step_notes = [], []
        for i, name in enumerate(STEPS):
            f = tk.Frame(steps, bg=BG)
            f.pack(fill="x", pady=2)
            ic = tk.Label(f, text="○", width=2, font=(FONT[0], 12), fg=DIM, bg=BG)
            ic.pack(side="left")
            tk.Label(f, text="%d. %s" % (i + 1, name), font=(FONT[0], 11), fg=TEXT, bg=BG, width=20,
                     anchor="w").pack(side="left")
            note = tk.Label(f, text="", font=FONT, fg=MUTED, bg=BG, anchor="w")
            note.pack(side="left", fill="x", expand=True)
            self.step_icons.append(ic)
            self.step_notes.append(note)

        self.bar = ttk.Progressbar(self, style="Acc.Horizontal.TProgressbar", maximum=100)
        self.bar.pack(fill="x", padx=22, pady=(8, 2))
        self.status = tk.Label(self, text="Připraveno. Klikni na Nainstalovat.", font=FONT, fg=MUTED, bg=BG,
                               anchor="w")
        self.status.pack(fill="x", padx=22)

        logf = tk.Frame(self, bg=PANEL, highlightthickness=1, highlightbackground=LINE)
        logf.pack(fill="both", expand=True, padx=22, pady=(8, 8))
        self.log = tk.Text(logf, height=8, bg=PANEL, fg=DIM, font=("Consolas", 9), relief="flat", bd=0,
                           wrap="word", highlightthickness=0, padx=8, pady=6)
        self.log.pack(fill="both", expand=True)
        self.log.configure(state="disabled")

        bottom = tk.Frame(self, bg=BG)
        bottom.pack(fill="x", padx=22, pady=(0, 16))
        self.v_desktop = tk.BooleanVar(value=True)
        self.v_start = tk.BooleanVar(value=True)
        for text, var in (("Zástupce na ploše", self.v_desktop), ("V nabídce Start", self.v_start)):
            tk.Checkbutton(bottom, text=text, variable=var, font=FONT, fg=TEXT, bg=BG, selectcolor=PANEL,
                           activebackground=BG, activeforeground=TEXT, highlightthickness=0).pack(side="left",
                                                                                                padx=(0, 12))
        self.close_btn = self._button(bottom, "Zavřít", self.destroy)
        self.close_btn.pack(side="right")
        self.go_btn = self._button(bottom, "Nainstalovat" if not is_repo(self.dest) else "Ověřit a doinstalovat",
                                   self.start, primary=True)
        self.go_btn.pack(side="right", padx=(0, 8))

    # --- akce
    def change_dest(self):
        d = filedialog.askdirectory(title="Kam dát aplikaci (vytvoří se v ní podsložka %s)" % APPNAME,
                                    initialdir=HERE)
        if d:
            d = os.path.normpath(d)
            self.dest = d if is_repo(d) else os.path.join(d, APPNAME)
            self.dest_lbl.configure(text=self.dest)

    def start(self):
        if self.done:
            self.launch()
            return
        self.go_btn.configure(state="disabled")
        self.change_btn.configure(state="disabled")
        self.worker = threading.Thread(target=self._run, daemon=True)
        self.worker.start()

    def launch(self):
        pyw = os.path.join(self.dest, ".venv", "Scripts", "pythonw.exe")
        subprocess.Popen([pyw, "-m", "aero_designer"], cwd=self.dest, creationflags=NO_WINDOW)
        self.destroy()

    # --- komunikace s vláknem
    def _poll(self):
        try:
            while True:
                kind, *a = self.q.get_nowait()
                if kind == "log":
                    self.log.configure(state="normal")
                    self.log.insert("end", a[0] + "\n")
                    self.log.see("end")
                    self.log.configure(state="disabled")
                elif kind == "status":
                    self.status.configure(text=a[0], fg=a[1] if len(a) > 1 else MUTED)
                elif kind == "step":
                    i, state, note = a
                    sym, col = {"run": ("◐", AMBER), "ok": ("✓", ACC), "fail": ("✗", RED),
                                "skip": ("–", DIM)}[state]
                    self.step_icons[i].configure(text=sym, fg=col)
                    self.step_notes[i].configure(text=note, fg=RED if state == "fail" else MUTED)
                elif kind == "progress":
                    v = a[0]
                    if v is None:
                        self.bar.configure(mode="indeterminate")
                        self.bar.start(12)
                    else:
                        self.bar.stop()
                        self.bar.configure(mode="determinate", value=v)
                elif kind == "ask":
                    question, box = a
                    box["answer"] = messagebox.askyesno(APPNAME, question, parent=self)
                    box["event"].set()
                elif kind == "info":
                    messagebox.showinfo(APPNAME, a[0], parent=self)
                elif kind == "finished":
                    ok = a[0]
                    self.bar.stop()
                    self.bar.configure(mode="determinate", value=100 if ok else self.bar["value"])
                    if ok:
                        self.done = True
                        self.go_btn.configure(text="Spustit aplikaci", state="normal")
                    else:
                        self.go_btn.configure(text="Zkusit znovu", state="normal")
                        if not is_repo(self.dest) and not is_repo(HERE):
                            self.change_btn.configure(state="normal")
        except queue.Empty:
            pass
        self.after(80, self._poll)

    def say(self, text):
        self.q.put(("log", text))

    def ask(self, question):
        box = {"event": threading.Event()}
        self.q.put(("ask", question, box))
        box["event"].wait()
        return box["answer"]

    def step(self, i, state, note=""):
        self.q.put(("step", i, state, note))

    def status_(self, text, color=MUTED):
        self.q.put(("status", text, color))

    def run(self, args, cwd=None, on_line=None, env=None):
        """Spustí příkaz bez okna konzole, výstup po řádcích do logu. -> návratový kód."""
        self.say("> " + " ".join(os.path.basename(a) if i == 0 else a for i, a in enumerate(args)))
        p = subprocess.Popen(args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
                             env=dict(os.environ, **(env or {})))
        for line in p.stdout:
            line = line.rstrip()
            if not line:
                continue
            if on_line is None or on_line(line) is not False:
                self.say("  " + line)
        return p.wait()

    # --- instalace (ve vlákně)
    def _run(self):
        try:
            ok = self._install()
        except Cancelled:
            ok = False
        except Exception as e:  # noqa: BLE001
            self.say("CHYBA: %s" % e)
            self.status_("Instalace selhala: %s" % e, RED)
            ok = False
        self.q.put(("finished", ok))

    def _install(self):
        # 1) Git
        self.step(0, "run")
        self.status_("Hledám Git…")
        git = find_git()
        if git is None:
            self.step(0, "fail", "není nainstalovaný")
            if not self.ask("Git není nainstalovaný. Je potřeba ke stažení aplikace a k jejím aktualizacím.\n\n"
                            "Nainstalovat ho teď? Stáhne se z oficiálního zdroje (winget) a Windows se zeptají "
                            "na povolení."):
                webbrowser.open("https://git-scm.com/download/win")
                self.status_("Nainstaluj Git (výchozí volby) a spusť instalaci znovu.", RED)
                raise Cancelled()
            if not shutil.which("winget"):
                webbrowser.open("https://git-scm.com/download/win")
                self.status_("Instalátor winget tu není – nainstaluj Git ze stránky a spusť instalaci znovu.", RED)
                raise Cancelled()
            self.status_("Instaluji Git…")
            self.q.put(("progress", None))
            self.run(["winget", "install", "--id", "Git.Git", "-e", "--source", "winget",
                      "--accept-package-agreements", "--accept-source-agreements"])
            git = find_git()
            if git is None:
                self.step(0, "fail", "instalace se nepovedla")
                self.status_("Git se nepodařilo nainstalovat – podívej se do výpisu.", RED)
                raise Cancelled()
        os.environ["PATH"] = os.path.dirname(git) + os.pathsep + os.environ.get("PATH", "")
        self.step(0, "ok", "nalezen")
        self.q.put(("progress", 10))

        # 2) Python
        self.step(1, "run")
        py = base_python()
        ver = sys.version.split()[0]
        if sys.version_info < (3, 10):
            self.step(1, "fail", "verze %s je moc stará" % ver)
            webbrowser.open("https://www.python.org/downloads/")
            self.status_("Potřebuji Python 3.10 nebo novější – nainstaluj ho a spusť instalaci znovu.", RED)
            raise Cancelled()
        self.step(1, "ok", "verze %s" % ver)
        self.q.put(("progress", 15))

        # 3) aplikace z GitHubu
        self.step(2, "run")
        dest = self.dest
        genv = {"GIT_TERMINAL_PROMPT": "0"}
        if is_repo(dest):
            if os.path.isfile(os.path.join(dest, ".dev")):
                self.step(2, "skip", "vývojářská složka – nestahuje se")
            else:
                self.status_("Kontroluji novou verzi…")
                if self.run([git, "fetch", "-q", "origin", "main"], cwd=dest, env=genv) == 0:
                    self.run([git, "merge", "-q", "--ff-only", "origin/main"], cwd=dest)
                self.step(2, "ok", "už stažená, aktuální")
        else:
            if os.path.exists(dest) and os.listdir(dest):
                self.step(2, "fail", "složka už existuje")
                self.status_("Složka %s už existuje a není to stažená aplikace – zvol jinou." % dest, RED)
                raise Cancelled()
            while True:
                self.status_("Stahuji aplikaci z GitHubu…")
                self.say("Zdroj: " + REPO_WEB)

                def prog(line):
                    m = re.search(r"(Receiving objects|Resolving deltas):\s+(\d+)%", line)
                    if m:
                        base, span = (15, 25) if m.group(1).startswith("Rec") else (40, 5)
                        self.q.put(("progress", base + span * int(m.group(2)) / 100))
                        return False                 # průběh nevypisovat řádek po řádku
                    return True
                rc = self.run([git, "clone", "--progress", REPO, dest], on_line=prog, env=genv)
                if rc == 0:
                    break
                if os.path.isdir(dest):
                    shutil.rmtree(dest, ignore_errors=True)
                self.step(2, "fail", "stažení se nepovedlo")
                if not self.ask("Stažení z GitHubu se nepovedlo – nejspíš chybí připojení k internetu "
                                "(podrobnosti jsou ve výpisu).\n\nZkusit to znovu?"):
                    self.status_("Stažení se nepovedlo.", RED)
                    raise Cancelled()
                self.step(2, "run")
            self.step(2, "ok", "staženo")
        self.q.put(("progress", 45))

        # 4) prostředí a knihovny
        self.step(3, "run")
        vpy = os.path.join(dest, ".venv", "Scripts", "python.exe")
        if os.path.isfile(vpy) and subprocess.run([vpy, "-c", "import sys"], creationflags=NO_WINDOW,
                                                  capture_output=True).returncode != 0:
            self.say("Stávající .venv nefunguje – vytvářím ho znovu.")
            shutil.rmtree(os.path.join(dest, ".venv"), ignore_errors=True)
        if not os.path.isfile(vpy):
            self.status_("Vytvářím prostředí Pythonu…")
            if self.run([py, "-m", "venv", ".venv"], cwd=dest) != 0:
                self.step(3, "fail", "prostředí nejde vytvořit")
                raise Cancelled()
        self.status_("Instaluji knihovny (PySide6, PyVista, VTK, gmsh…) – poprvé to trvá několik minut.")
        self.q.put(("progress", None))
        count = [0]

        def pipline(line):
            if line.startswith(("Collecting", "Requirement already satisfied")):
                count[0] += 1
                self.q.put(("status", "Instaluji knihovny… (%d)  %s" % (count[0], line.split(" in ")[0][:90]),
                            MUTED))
            return not line.startswith("Requirement already satisfied")
        rc = self.run([vpy, "-m", "pip", "install", "--disable-pip-version-check", "--progress-bar", "off", "-r",
                       "requirements.txt"], cwd=dest, on_line=pipline)
        if rc != 0:
            self.step(3, "fail", "instalace knihoven selhala")
            self.status_("Instalace knihoven selhala – podívej se do výpisu (často chybí internet).", RED)
            raise Cancelled()
        self.status_("Kontroluji instalaci…")
        rc = self.run([vpy, "-c", "import PySide6, pyvista, pyvistaqt, vtk, gmsh, numpy, matplotlib, paramiko, "
                       "keyring, aero_designer.mainwindow, aero_designer.updater as u; "
                       "print('aktualizace:', 'ano' if u.available() else 'NE')"], cwd=dest)
        if rc != 0:
            self.step(3, "fail", "kontrola selhala")
            raise Cancelled()
        self.step(3, "ok", "nainstalováno")
        self.q.put(("progress", 90))

        # 5) zástupci
        self.step(4, "run")
        args = [vpy, "-m", "aero_designer.shortcuts"]
        if not self.v_desktop.get():
            args.append("--no-desktop")
        if not self.v_start.get():
            args.append("--no-start")
        if self.run(args, cwd=dest) != 0:
            self.step(4, "fail", "nepodařilo se – aplikaci spustíš i souborem ve složce")
        else:
            where = ["ve složce aplikace"] + (["na ploše"] if self.v_desktop.get() else []) + \
                    (["v nabídce Start"] if self.v_start.get() else [])
            self.step(4, "ok", ", ".join(where))
        self.q.put(("progress", 100))
        self.status_("Hotovo. Aplikace se bude aktualizovat sama.", ACC)
        if dest != HERE and not is_repo(HERE) and any(n.lower().endswith(".acd") or n == "cfd_batches"
                                                       for n in os.listdir(HERE)):
            self.q.put(("info", "Aplikace je v nové složce:\n%s\n\nZe staré složky si do ní přesuň svoje projekty "
                                ".acd a složku cfd_batches. Starou verzi pak můžeš smazat." % dest))
        return True


if __name__ == "__main__":
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)       # ostré písmo na monitorech s měřítkem
        except Exception:  # noqa: BLE001
            pass
    Installer().mainloop()
