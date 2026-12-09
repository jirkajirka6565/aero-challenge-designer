"""Aktualizace aplikace z GitHubu (soukromý repozitář, přes git).

Složka aplikace je klon repozitáře. Při spuštění se stáhne stav větve `main`; když je na GitHubu novější verze,
nahraje se ještě před otevřením okna (případně se doinstalují knihovny z requirements.txt) a aplikace se spustí
znovu. Za běhu se kontroluje každých CHECK_EVERY_MIN minut a nová verze se nabídne lištou nahoře.

Soubory, které má uživatel změněné u sebe a které nová verze také mění (např. projekt .acd v repozitáři),
se před aktualizací zazálohují vedle jako  jméno.lokalni-RRRRMMDD-HHMM.přípona  – nic se neztratí.

Vývojářský počítač má ve složce aplikace soubor `.dev`: tam se nic nestahuje samo, jen se ukáže, že je
na GitHubu novější verze (vydává se skriptem publikovat.bat).
"""
import os
import shutil
import subprocess
import sys
import time

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BRANCH = "main"
CHECK_EVERY_MIN = 30
FETCH_TIMEOUT = 25          # s – bez internetu se aplikace nesmí dlouho zdržet


def _run(args, timeout=60, cwd=APP_DIR):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", LC_ALL="C.UTF-8")
    flags = 0x08000000 if sys.platform == "win32" else 0          # CREATE_NO_WINDOW – žádné černé okno
    try:
        r = subprocess.run(args, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, env=env, creationflags=flags)
        return r.returncode, r.stdout.rstrip(), r.stderr.strip()       # zleva ne: stav gitu začíná mezerou
    except subprocess.TimeoutExpired:
        return 124, "", "vypršel čas (%d s)" % timeout
    except OSError as e:
        return 127, "", str(e)


def git_exe():
    """git z PATH, jinak z obvyklých míst instalace Git for Windows (hned po instalaci PATH ještě nemusí sedět)."""
    found = shutil.which("git")
    if found:
        return found
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")):
        p = os.path.join(base or "", "Git", "cmd", "git.exe")
        if base and os.path.isfile(p):
            return p
    return None


def _git(*args, timeout=60):
    return _run([git_exe() or "git", "-c", "core.quotepath=false", *args], timeout=timeout)


def available():
    """Složka aplikace je git klon a git je nainstalovaný."""
    return os.path.isdir(os.path.join(APP_DIR, ".git")) and git_exe() is not None


def is_dev():
    return os.path.isfile(os.path.join(APP_DIR, ".dev"))


def version():
    """Krátký popis verze: 'a1b2c3d · 09.12.2026 14:05' (nebo jen číslo verze mimo git)."""
    from . import __version__
    if not available():
        return __version__
    rc, out, _ = _git("log", "-1", "--format=%h · %cd", "--date=format:%d.%m.%Y %H:%M", timeout=10)
    return out.strip() if rc == 0 and out.strip() else __version__


def check(fetch=True):
    """Stav proti GitHubu: {"behind": počet novějších verzí, "log": [popisy], "deps": mění se knihovny,
    "error": text}."""
    if not available():
        return {"behind": 0, "error": "složka aplikace není klon repozitáře nebo chybí git"}
    if fetch:
        rc, _, err = _git("fetch", "--quiet", "origin", BRANCH, timeout=FETCH_TIMEOUT)
        if rc != 0:
            return {"behind": 0, "error": err or "git fetch selhal"}
    rc, out, err = _git("rev-list", "--count", "HEAD..origin/" + BRANCH, timeout=10)
    if rc != 0:
        return {"behind": 0, "error": err}
    behind = int(out.strip() or 0)
    res = {"behind": behind, "log": [], "deps": False}
    if behind:
        _, log, _ = _git("log", "--format=%s", "-n", "15", "HEAD..origin/" + BRANCH, timeout=10)
        res["log"] = [s for s in log.splitlines() if s.strip()]
        _, names, _ = _git("diff", "--name-only", "HEAD", "origin/" + BRANCH, timeout=10)
        res["deps"] = "requirements.txt" in names.splitlines()
    return res


def _backup(rel):
    p = os.path.join(APP_DIR, rel)
    root, ext = os.path.splitext(p)
    dst = "%s.lokalni-%s%s" % (root, time.strftime("%Y%m%d-%H%M"), ext)
    shutil.copy2(p, dst)
    return os.path.relpath(dst, APP_DIR)


def apply(progress=None):
    """Nahraje stažený stav origin/main. -> {"ok", "backups": [zálohy], "deps": knihovny doinstalovány,
    "error"}. Volat až po check()."""
    say = progress or (lambda _m: None)
    say("Připravuji aktualizaci…")
    target = "origin/" + BRANCH
    _, names, _ = _git("diff", "--name-only", "HEAD", target, timeout=20)
    upstream = set(names.splitlines())
    _, st, _ = _git("status", "--porcelain", "--untracked-files=all", timeout=20)
    backups = []
    for line in st.splitlines():
        if len(line) < 4:
            continue
        code, rel = line[:2], line[3:].strip().strip('"')
        if " -> " in rel:
            rel = rel.split(" -> ", 1)[1]
        if rel not in upstream:
            continue
        full = os.path.join(APP_DIR, rel)
        if os.path.isfile(full):
            backups.append(_backup(rel))
        if code == "??":                    # stejný soubor přibyl v nové verzi – lokální kopie je v záloze
            if os.path.isfile(full):
                os.remove(full)
        else:
            _git("checkout", "--", rel, timeout=20)
    _, deps_names, _ = _git("diff", "--name-only", "HEAD", target, "--", "requirements.txt", timeout=10)
    say("Nahrávám novou verzi…")
    rc, _, err = _git("merge", "--ff-only", target, timeout=60)
    if rc != 0:
        return {"ok": False, "backups": backups, "deps": False,
                "error": "nová verze nejde nahrát (%s)" % (err or rc)}
    deps = bool(deps_names.strip())
    if deps:
        say("Instaluji nové knihovny (může to chvíli trvat)…")
        rc, _, err = _run([python_exe(), "-m", "pip", "install", "--disable-pip-version-check", "-q", "-r",
                           os.path.join(APP_DIR, "requirements.txt")], timeout=1800)
        if rc != 0:
            return {"ok": False, "backups": backups, "deps": True,
                    "error": "instalace knihoven selhala – spusť Instalace Aero Challenge Designer (%s)" % err[-300:]}
    return {"ok": True, "backups": backups, "deps": deps}


def python_exe():
    """python.exe vedle pythonw.exe (pip a restart z konzolové verze nejdou, okenní ano)."""
    exe = sys.executable
    d, name = os.path.split(exe)
    if name.lower() == "pythonw.exe" and os.path.isfile(os.path.join(d, "python.exe")):
        return os.path.join(d, "python.exe")
    return exe


def restart():
    """Spustí aplikaci znovu (novou verzi); volající pak ukončí tuhle."""
    exe = sys.executable
    d, name = os.path.split(exe)
    if name.lower() == "python.exe" and os.path.isfile(os.path.join(d, "pythonw.exe")):
        exe = os.path.join(d, "pythonw.exe")
    flags = 0x00000008 | 0x00000200 if sys.platform == "win32" else 0     # DETACHED_PROCESS | NEW_PROCESS_GROUP
    subprocess.Popen([exe, "-m", "aero_designer"], cwd=APP_DIR, creationflags=flags, close_fds=True)


# ------------------------------------------------------------------ Qt: při spuštění a za běhu
def startup(app):
    """Před otevřením okna: najde-li novou verzi, nahraje ji a vrátí True (pak se má aplikace restartovat).
    Na vývojářském počítači (.dev) a bez gitu nedělá nic."""
    if not available() or is_dev():
        return False
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QLabel, QMessageBox
    from .theme import K
    splash = QLabel("Aero Challenge Designer\nKontroluji aktualizace…")
    splash.setWindowFlags(Qt.SplashScreen | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
    splash.setAlignment(Qt.AlignCenter)
    splash.setStyleSheet("background: %s; color: %s; border: 1px solid %s; padding: 22px 34px; font-size: 13px;"
                         % (K["panel"], K["text"], K["acc"]))
    splash.show()
    app.processEvents()

    def say(msg):
        splash.setText("Aero Challenge Designer\n" + msg)
        app.processEvents()
    res = _in_thread(app, check)
    if res.get("error") or not res.get("behind"):
        splash.close()
        return False
    say("Nová verze (%d změn) – stahuji…" % res["behind"])
    out = _in_thread(app, lambda: apply(progress=None), say_fn=say,
                     msg="Instaluji nové knihovny…" if res.get("deps") else "Nahrávám novou verzi…")
    splash.close()
    if not out.get("ok"):
        QMessageBox.warning(None, "Aktualizace", "Aktualizace se nepovedla: %s\n\nAplikace se spustí ve stávající "
                            "verzi." % out.get("error"))
        return False
    if out.get("backups"):
        QMessageBox.information(None, "Aktualizace", "Nová verze přepsala soubory, které jsi měl upravené. Tvoje "
                                "verze jsou uložené vedle:\n\n" + "\n".join(out["backups"]))
    return True


def _in_thread(app, fn, say_fn=None, msg=None):
    """Spustí fn ve vlákně a mezitím nechá běžet události Qt (okno nezamrzne)."""
    import threading
    box = {}

    def run():
        try:
            box["r"] = fn()
        except Exception as e:  # noqa: BLE001
            box["r"] = {"ok": False, "behind": 0, "error": str(e)}
    t = threading.Thread(target=run, daemon=True)
    t.start()
    if say_fn and msg:
        say_fn(msg)
    while t.is_alive():
        app.processEvents()
        t.join(0.05)
    return box["r"]
