"""Poloha dílu platformy v návrhu: posun + otočení kolem středu dílu (u heatboxu střed jeho obalového kvádru).

Bod dílu P (souřadnice platformy, bez posunu) leží v návrhu v  R · (P − c0) + c0 + off.
Otočení se ukládá jako úhly [rx, ry, rz] ve stupních, R = Rz · Ry · Rx (nejdřív kolem x, pak y, pak z –
vše kolem pevných os auta).
"""
import numpy as np

SNAP_STEPS = (0.0, 1.0, 5.0, 15.0, 30.0, 45.0, 90.0)     # krok přichytávání úhlu [°], 0 = vypnuto


def rot_matrix(rot):
    rx, ry, rz = np.radians(np.asarray(rot, float))
    cx, sx, cy, sy, cz, sz = np.cos(rx), np.sin(rx), np.cos(ry), np.sin(ry), np.cos(rz), np.sin(rz)
    Rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
    Ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
    Rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
    return Rz @ Ry @ Rx


def axis_matrix(ax, deg):
    """Otočení o deg stupňů kolem osy auta ax (0 = x, 1 = y, 2 = z)."""
    r = [0.0, 0.0, 0.0]
    r[ax] = deg
    return rot_matrix(r)


def _norm_deg(a):
    a = (a + 180.0) % 360.0 - 180.0
    return 180.0 if abs(a + 180.0) < 1e-9 else a


def euler_deg(R):
    """Úhly [rx, ry, rz] (stupně) z matice R = Rz · Ry · Rx; zaokrouhlené na tisíciny."""
    R = np.asarray(R, float)
    sy = float(np.clip(-R[2, 0], -1.0, 1.0))
    ry = np.arcsin(sy)
    if abs(np.cos(ry)) > 1e-6:
        rx = np.arctan2(R[2, 1], R[2, 2])
        rz = np.arctan2(R[1, 0], R[0, 0])
    else:                                   # natočení o ±90° kolem y: x a z splývají, z = 0
        rz = 0.0
        rx = np.arctan2(-R[1, 2], R[1, 1])
    out = [_norm_deg(round(float(np.degrees(a)), 3)) for a in (rx, ry, rz)]
    return [0.0 if abs(a) < 1e-9 else a for a in out]


def snap(deg, step):
    """Přichytí úhel na násobek kroku (step <= 0: beze změny)."""
    return float(round(deg / step) * step) if step and step > 0 else float(deg)


class Pose:
    def __init__(self, off=(0.0, 0.0, 0.0), rot=(0.0, 0.0, 0.0), pivot=(0.0, 0.0, 0.0)):
        self.off = np.asarray(off, float).reshape(3)
        self.rot = [float(v) for v in np.asarray(rot, float).reshape(3)]
        self.c0 = np.asarray(pivot, float).reshape(3)
        self.R = rot_matrix(self.rot)
        self.rotated = any(abs(v) > 1e-9 for v in self.rot)

    def apply(self, P):
        P = np.asarray(P, float)
        if not self.rotated:
            return P + self.off
        return (P - self.c0) @ self.R.T + self.c0 + self.off

    def inv(self, P):
        P = np.asarray(P, float)
        if not self.rotated:
            return P - self.off
        return (P - self.c0 - self.off) @ self.R + self.c0

    def dir(self, n):
        n = np.asarray(n, float)
        return n @ self.R.T if self.rotated else n.copy()

    def center(self):
        """Střed otáčení v souřadnicích návrhu."""
        return self.c0 + self.off

    def matrix(self):
        """Matice 4×4 (pro VTK a pyvista transform)."""
        M = np.eye(4)
        M[:3, :3] = self.R
        M[:3, 3] = self.c0 + self.off - self.R @ self.c0
        return M

    def poly(self, mesh):
        """Kopie sítě pyvista v poloze dílu."""
        out = mesh.copy()
        out.points = self.apply(np.asarray(mesh.points, float))
        return out

    def aabb(self, lo, hi):
        """Obalový kvádr (osový) otočeného kvádru lo..hi."""
        C = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])], float)
        W = self.apply(C)
        return W.min(axis=0), W.max(axis=0)
