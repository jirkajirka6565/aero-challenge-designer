"""Nastavení jen pro tento počítač (registr Windows přes QSettings) – nepatří do projektu ani do repozitáře.

Klíče: "cluster/host" (adresa přihlašovacího uzlu), "cluster/ansys_license" (licenční server ANSYS, port@server).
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
