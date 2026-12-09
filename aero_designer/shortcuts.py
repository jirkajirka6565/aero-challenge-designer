"""Zástupci Windows (.lnk) s ikonou aplikace: ve složce aplikace, na ploše a v nabídce Start.

Zástupce spouští přímo .venv\\Scripts\\pythonw.exe -m aero_designer (bez okna konzole).
Použití:  python -m aero_designer.shortcuts [--no-desktop] [--no-start]
"""
import ctypes
import os
import subprocess
import sys

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = "Aero Challenge Designer"
ICON = os.path.join(APP_DIR, "aero_designer", "resources", "app.ico")


def _known_folder(csidl):
    """Cesta ke složce Windows (plocha, nabídka Start) – i když je plocha přesměrovaná do OneDrive."""
    buf = ctypes.create_unicode_buffer(260)
    if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buf) == 0:
        return buf.value
    return None


def target():
    return os.path.join(APP_DIR, ".venv", "Scripts", "pythonw.exe")


def locations(desktop=True, start=True, folder=True):
    out = []
    if folder:
        out.append(os.path.join(APP_DIR, NAME + ".lnk"))
    if desktop:
        d = _known_folder(0x10)                  # CSIDL_DESKTOPDIRECTORY
        if d:
            out.append(os.path.join(d, NAME + ".lnk"))
    if start:
        d = _known_folder(0x02)                  # CSIDL_PROGRAMS (Start → Programy)
        if d:
            out.append(os.path.join(d, NAME + ".lnk"))
    return out


_PS = r"""
$ws = New-Object -ComObject WScript.Shell
foreach ($p in ($env:AERO_LNK -split '\|')) {
  $s = $ws.CreateShortcut($p)
  $s.TargetPath = $env:AERO_TARGET
  $s.Arguments = '-m aero_designer'
  $s.WorkingDirectory = $env:AERO_DIR
  $s.IconLocation = $env:AERO_ICON + ',0'
  $s.Description = 'Aero Challenge Designer'
  $s.Save()
}
"""


def create(desktop=True, start=True, folder=True):
    """Vytvoří (přepíše) zástupce. Vrací seznam vytvořených cest."""
    if sys.platform != "win32":
        return []
    paths = locations(desktop, start, folder)
    env = dict(os.environ, AERO_LNK="|".join(paths), AERO_TARGET=target(), AERO_DIR=APP_DIR, AERO_ICON=ICON)
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS], env=env,
                       capture_output=True, text=True, creationflags=0x08000000)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "zástupce nejde vytvořit")
    return [p for p in paths if os.path.isfile(p)]


if __name__ == "__main__":
    made = create(desktop="--no-desktop" not in sys.argv, start="--no-start" not in sys.argv)
    for p in made:
        print(p)
