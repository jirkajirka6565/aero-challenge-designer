"""Spustí Aero Challenge Designer bez okna konzole.
Není-li aplikace ještě nainstalovaná (chybí .venv), otevře instalaci.
Pohodlnější je zástupce s ikonou, který vytvoří instalace (ve složce, na ploše, ve Startu)."""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
pyw = os.path.join(HERE, ".venv", "Scripts", "pythonw.exe")
if os.path.isfile(pyw):
    subprocess.Popen([pyw, "-m", "aero_designer"], cwd=HERE, creationflags=0x08000000)
else:
    subprocess.Popen([sys.executable, os.path.join(HERE, "Instalace Aero Challenge Designer.pyw")], cwd=HERE)
