"""Čtení sestav a dílů Autodesk Inventor (.iam/.ipt) bez ručního převodu.

Inventor ukládá geometrii v uzavřeném formátu, proto se soubor otevře v nainstalovaném Inventoru
(skrytě, přes COM z PowerShellu) a uloží se do dočasného STEPu. Ten se načte přes gmsh: každé
těleso sestavy zvlášť i s názvem výskytu (např. "intake_front_dlouha:1") a plochami B-rep.
"""
import os
import subprocess
import tempfile

import numpy as np

PS_SCRIPT = r"""
param([string]$src, [string]$dst)
$ErrorActionPreference = "Stop"
[Threading.Thread]::CurrentThread.CurrentCulture = [Globalization.CultureInfo]::InvariantCulture
$own = $false
try {
  try { $inv = [Runtime.InteropServices.Marshal]::GetActiveObject("Inventor.Application"); Write-Output ">> Inventor uz bezi, pouziji ho" }
  catch { Write-Output ">> Spoustim Inventor (skryte)..."; $inv = New-Object -ComObject Inventor.Application; $own = $true; $inv.Visible = $false }
  $inv.SilentOperation = $true
  $was = $false
  foreach ($d in $inv.Documents) { if ($d.FullFileName -eq $src) { $was = $true } }
  Write-Output ">> Oteviram $([IO.Path]::GetFileName($src))"
  $doc = $inv.Documents.Open($src, $false)
  if ($doc.DocumentType -eq 12291) {
    foreach ($oc in $doc.ComponentDefinition.Occurrences) {
      Write-Output (">> dil: " + $oc.Name + $(if ($oc.Suppressed) { " (potlaceny)" } else { "" }))
    }
  }
  Write-Output ">> Ukladam STEP"
  $doc.SaveAs($dst, $true)
  if (-not $was) { $doc.Close($true) }
  Write-Output ">> HOTOVO"
}
catch { Write-Output (">> CHYBA: " + $_.Exception.Message) }
finally { if ($own -and $inv) { $inv.Quit() } }
"""


class InventorError(RuntimeError):
    pass


def inventor_installed():
    """Je v systému zaregistrovaný Inventor (COM Inventor.Application)?"""
    try:
        import winreg
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"Inventor.Application\CLSID"))
        return True
    except OSError:
        return False


def export_step(src, dst, log=None, timeout=900):
    """Otevře .iam/.ipt v Inventoru a uloží ho jako STEP (dst). log(text) dostává průběh."""
    src = os.path.abspath(src)
    dst = os.path.abspath(dst)
    if not inventor_installed():
        raise InventorError("Inventor není na tomto počítači nainstalovaný. Uložte sestavu z Inventoru jako STEP "
                            "a načtěte STEP.")
    fd, script = tempfile.mkstemp(suffix=".ps1", prefix="aero_inv_")
    with os.fdopen(fd, "w", encoding="utf-8-sig") as f:
        f.write(PS_SCRIPT)
    if os.path.exists(dst):
        os.remove(dst)
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        p = subprocess.Popen(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                              "-File", script, "-src", src, "-dst", dst],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             creationflags=flags, text=True, encoding="utf-8", errors="replace")
        err = None
        try:
            for line in p.stdout:
                line = line.strip()
                if not line:
                    continue
                if line.startswith(">> CHYBA"):
                    err = line[3:]
                if log is not None and line.startswith(">>"):
                    log(line[3:])
            p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            raise InventorError("Inventor neodpověděl do %d s." % timeout)
        if err:
            raise InventorError(err.replace("CHYBA: ", "Inventor: "))
        if not os.path.exists(dst) or os.path.getsize(dst) < 100:
            raise InventorError("Inventor nevytvořil STEP (výstup chybí).")
    finally:
        try:
            os.remove(script)
        except OSError:
            pass
    return dst


def read_step(path, size=1.6):
    """Tělesa ze STEPu: [{label, name, base, mesh (PolyData, mm), faces: [(typ, PolyData)]}]."""
    import gmsh
    import pyvista as pv
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("Geometry.OCCImportLabels", 1)
        gmsh.option.setString("Geometry.OCCTargetUnit", "MM")
        gmsh.model.add("import")
        gmsh.model.occ.importShapes(path)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 24)
        gmsh.option.setNumber("Mesh.MeshSizeMax", size)
        gmsh.option.setNumber("Mesh.MeshSizeMin", 0.2)
        gmsh.model.mesh.generate(2)
        nt, xyz, _ = gmsh.model.mesh.getNodes()
        P = xyz.reshape(-1, 3)
        idx = np.zeros(int(nt.max()) + 1, np.int64)
        idx[nt.astype(np.int64)] = np.arange(len(nt))
        out = []
        for dim, tag in gmsh.model.getEntities(3):
            label = gmsh.model.getEntityName(dim, tag) or "Těleso %d" % tag
            parts = [p for p in label.split("/") if p]
            name = parts[-2] if len(parts) >= 2 else parts[-1]          # výskyt v sestavě (např. "díl:1")
            faces, tris_all = [], []
            for _, s in gmsh.model.getBoundary([(dim, tag)], oriented=False):
                s = abs(s)
                tris = []
                et, _, en = gmsh.model.mesh.getElements(2, s)
                for e, n in zip(et, en):
                    if e == 2:
                        tris.append(n.reshape(-1, 3))
                if not tris:
                    continue
                t = idx[np.vstack(tris).astype(np.int64)]
                tris_all.append(t)
                faces.append((gmsh.model.getType(2, s), t))
            if not tris_all:
                continue
            T = np.vstack(tris_all)
            used = np.unique(T)
            remap = np.full(len(P), -1, np.int64)
            remap[used] = np.arange(len(used))
            pts = P[used].copy()

            def poly(t):
                return pv.PolyData(pts, np.column_stack([np.full(len(t), 3), remap[t]]).ravel())
            mesh = poly(T).clean(tolerance=1e-6)
            out.append({"label": label, "name": name, "base": name.split(":")[0],
                        "mesh": mesh, "faces": [(ty, poly(t).clean(tolerance=1e-6)) for ty, t in faces]})
        return out
    finally:
        gmsh.finalize()
