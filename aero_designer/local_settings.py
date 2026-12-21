"""Nastavení jen pro tento počítač (registr Windows přes QSettings) – nepatří do projektu ani do repozitáře.

Klíče: "cluster/host" (adresa přihlašovacího uzlu). Dřívější "cluster/ansys_license" (licenční server ANSYS) se
už nepoužívá – licenci bere Fluent z nastavení clusteru – a tab Odeslání ho smaže.
"""
from PySide6.QtCore import QSettings


def _qs():
    return QSettings("SkodaAeroChallenge", "AeroChallengeDesigner")


def get(key, default=""):
    v = _qs().value(key, default)
    return default if v is None else str(v)


def put(key, value):
    s = _qs()
    s.setValue(key, value)
    s.sync()


def remove(key):
    s = _qs()
    if s.contains(key):
        s.remove(key)
        s.sync()
