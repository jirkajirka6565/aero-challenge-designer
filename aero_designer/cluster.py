"""Spojeni s clusterem Chronos pres SSH/SFTP (paramiko).

Prevzato z HotWing Traineru (hw/cluster.py, 11/2026, puvodne z Fluent Configuratoru): pripojeni,
prikazy na prihlasovacim i vypocetnim uzlu, SFTP, stav uzlu (chronos status).
Heslo: jen v OS keyringu - sluzba AeroChallengeDesigner, pri cteni zalozne i FluentConfigurator
a HotWingTrainer (stejny ucet). Nikdy do souboru ani logu.


Prihlasovaci uzel (adresa se zadava v aplikaci, uklada se jen v tomto pocitaci) slouzi k prenosu souboru a cteni stavu
(sdileny /home). Fluent bezi na vypocetnim uzlu (nXX): prikaz se na nej posle
`ssh nXX` z prihlasovaciho uzlu, nebo - kdyz to nejde bez hesla - tunelem
pres prihlasovaci uzel se stejnymi udaji.
"""
from __future__ import annotations

import posixpath
import re
import time
import shlex
import socket
import stat
import threading
from pathlib import Path

DEFAULT_HOST = ""          # adresa clusteru se zadava v aplikaci (local_settings), ne v kodu
KEYRING_SERVICE = "AeroChallengeDesigner"
KEYRING_FALLBACKS = ("FluentConfigurator", "HotWingTrainer")


class ClusterError(Exception):
    pass


def save_password(host, user, password):
    try:
        import keyring
        keyring.set_password(KEYRING_SERVICE, "%s@%s" % (user, host), password)
        return True
    except Exception:
        return False


def load_password(host, user):
    try:
        import keyring
        for svc in (KEYRING_SERVICE,) + KEYRING_FALLBACKS:
            pw = keyring.get_password(svc, "%s@%s" % (user, host))
            if pw:
                return pw
    except Exception:
        pass
    return None


def forget_password(host, user):
    try:
        import keyring
        keyring.delete_password(KEYRING_SERVICE, "%s@%s" % (user, host))
    except Exception:
        pass


class Cluster:
    def __init__(self, host=DEFAULT_HOST, user="", password=None, port=22):
        self.host, self.user, self.password, self.port = host, user, password, int(port or 22)
        self.client = None
        self._sftp = None
        self._home = None
        self._jump = {}           # uzel -> SSHClient pres tunel
        self._node_mode = None    # "ssh" | "jump"
        self.lock = threading.RLock()
        # jeden SFTP kanal nesmi pouzivat dve vlakna najednou ("Garbage packet received"):
        # kratke operace sdileji kanal pod zamkem, dlouhe prenosy maji vlastni kanal
        self.sftp_lock = threading.RLock()

    # ------------------------------------------------------------------
    def connect(self, timeout=15):
        import paramiko
        with self.lock:
            self.close()
            c = paramiko.SSHClient()
            c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            try:
                c.connect(self.host, port=self.port, username=self.user, password=self.password or None,
                          timeout=timeout, banner_timeout=timeout, auth_timeout=timeout,
                          look_for_keys=not self.password, allow_agent=not self.password)
            except paramiko.AuthenticationException:
                raise ClusterError("Přihlášení odmítnuto: špatné jméno nebo heslo.")
            except (socket.timeout, TimeoutError):
                raise ClusterError("Cluster neodpovídá. Jsi připojený k VPN fakulty?")
            except socket.gaierror:
                raise ClusterError("Adresa %s nejde přeložit. Jsi připojený k VPN?" % self.host)
            except (OSError, paramiko.SSHException) as e:
                raise ClusterError("Nelze se připojit: %s" % e)
            c.get_transport().set_keepalive(30)
            self.client = c
            self._home = None
            return self

    def close(self):
        with self.lock:
            for j in self._jump.values():
                try:
                    j.close()
                except Exception:
                    pass
            self._jump = {}
            if self._sftp:
                try:
                    self._sftp.close()
                except Exception:
                    pass
            self._sftp = None
            if self.client:
                try:
                    self.client.close()
                except Exception:
                    pass
            self.client = None

    @property
    def connected(self):
        t = self.client.get_transport() if self.client else None
        return bool(t and t.is_active())

    def _need(self):
        if not self.connected:
            raise ClusterError("Nejsi připojený ke clusteru.")

    # ------------------------------------------------------------------
    def run(self, cmd, timeout=60):
        """Prikaz na prihlasovacim uzlu -> (kod, stdout, stderr)."""
        self._need()
        with self.lock:
            try:
                _, out, err = self.client.exec_command(cmd, timeout=timeout)
                o = out.read().decode("utf-8", "replace")
                e = err.read().decode("utf-8", "replace")
                return out.channel.recv_exit_status(), o, e
            except socket.timeout:
                raise ClusterError("Příkaz na clusteru trval příliš dlouho: %s" % cmd[:60])

    def home(self):
        if self._home is None:
            with self.sftp_lock:
                self._home = self.sftp().normalize(".")
        return self._home

    def abspath(self, path):
        path = str(path).strip()
        if path.startswith("~/"):
            path = posixpath.join(self.home(), path[2:])
        elif path == "~":
            path = self.home()
        elif not path.startswith("/"):
            path = posixpath.join(self.home(), path)
        return posixpath.normpath(path)

    # ------------------------------------------------------------------
    def node_status(self):
        """Stav uzlu z `chronos status` -> (uzly, puvodni vypis, prikaz).
        uzly = [{"node": "n20", "state": "free"|"busy"|"?", "line": "..."}]."""
        text, used = "", ""
        for cmd in ("chronos status", "bash -lc 'chronos status'", "bash -ic 'chronos status'",
                    "chronos free", "bash -ic 'chronos free'"):
            code, out, err = self.run(cmd + " 2>&1", timeout=40)
            t = clean_shell_noise(out + err)
            if t and not re.search(r"command not found|not found|nenalezen|No such file", t, re.I):
                text, used = t, cmd
                break
            text, used = text or t, used or cmd
        return parse_node_status(text), text, used

    def free_nodes(self):
        """Kompatibilita: (seznam volnych uzlu, vypis)."""
        nodes, text, _ = self.node_status()
        free = [n["node"] for n in nodes if n["state"] == "free"]
        return free or [n["node"] for n in nodes], text

    def logout(self):
        """Odhlasit se z uzlu i z prihlasovaciho serveru (a uklidit nase ssh na uzly)."""
        try:
            if self.connected and self._node_mode == "ssh":
                self.run("pkill -u \"$USER\" -f '^ssh -o BatchMode=yes -o StrictHostKeyChecking=no "
                         "-o ConnectTimeout=10 ' 2>/dev/null; true", timeout=10)
        except Exception:
            pass
        self.close()

    def node_run(self, node, cmd, timeout=60):
        """Prikaz na vypocetnim uzlu."""
        self._need()
        if self._node_mode in (None, "ssh"):
            code, o, e = self.run("ssh -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=10 %s %s"
                                  % (shlex.quote(node), shlex.quote(cmd)), timeout=timeout)
            if code != 255:
                self._node_mode = "ssh"
                return code, o, e
            if self._node_mode == "ssh":
                raise ClusterError("Uzel %s neodpovídá: %s" % (node, (e or o).strip()[:200]))
        j = self._jump_client(node)
        with self.lock:
            _, out, err = j.exec_command(cmd, timeout=timeout)
            o = out.read().decode("utf-8", "replace")
            e = err.read().decode("utf-8", "replace")
            self._node_mode = "jump"
            return out.channel.recv_exit_status(), o, e

    def _jump_client(self, node):
        import paramiko
        c = self._jump.get(node)
        if c and c.get_transport() and c.get_transport().is_active():
            return c
        with self.lock:
            try:
                ch = self.client.get_transport().open_channel("direct-tcpip", (node, 22), ("127.0.0.1", 0),
                                                              timeout=15)
                c = paramiko.SSHClient()
                c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
                c.connect(node, username=self.user, password=self.password or None, sock=ch, timeout=15,
                          look_for_keys=not self.password, allow_agent=not self.password)
            except Exception as e:
                raise ClusterError("Na uzel %s se nejde dostat ani přes ssh, ani tunelem: %s" % (node, e))
            self._jump[node] = c
            return c

    # ------------------------------------------------------------------
    def sftp(self):
        self._need()
        with self.lock:
            if self._sftp is None:
                client = self.client
                if client is None:          # mezitim odpojeno (jine vlakno zavrelo spojeni)
                    raise ClusterError("Nejsi připojený ke clusteru.")
                self._sftp = client.open_sftp()
            return self._sftp

    def own_sftp(self):
        """Samostatny SFTP kanal pro dlouhy prenos (zavrit po pouziti)."""
        self._need()
        with self.lock:
            return self.client.open_sftp()

    def _alive_or_raise(self, e):
        tr = self.client.get_transport() if self.client else None
        if tr is None or not tr.is_active():
            raise ClusterError("Spojení s clusterem se přerušilo (%s). Připoj se znovu." % e)

    def mkdirs(self, path):
        with self.sftp_lock:
            s = self.sftp()
            cur = "/"
            for part in self.abspath(path).strip("/").split("/"):
                cur = posixpath.join(cur, part)
                try:
                    s.stat(cur)
                except IOError:
                    s.mkdir(cur)

    def upload(self, files: dict, remote_dir, progress=None):
        """files = {jmeno: bytes | str | Path}. progress(jmeno, hotovo, celkem)."""
        import paramiko
        rd = self.abspath(remote_dir)
        self.mkdirs(rd)
        s = self.own_sftp()
        try:
            for name, content in files.items():
                dst = posixpath.join(rd, name)
                if isinstance(content, Path):
                    s.put(str(content), dst,
                          callback=(lambda a, b, n=name: progress(n, a, b)) if progress else None)
                else:
                    data = content.encode("utf-8") if isinstance(content, str) else content
                    with s.open(dst, "wb") as fh:
                        fh.write(data)
                    if progress:
                        progress(name, len(data), len(data))
                if name.endswith(".sh"):
                    s.chmod(dst, 0o755)
        except (paramiko.SSHException, EOFError, OSError) as e:
            self._alive_or_raise(e)
            raise
        finally:
            try:
                s.close()
            except Exception:
                pass
        return rd

    def listdir(self, remote_dir):
        """[(jmeno, velikost, mtime)] souboru ve slozce (bez podslozek)."""
        try:
            with self.sftp_lock:
                items = self.sftp().listdir_attr(self.abspath(remote_dir))
        except IOError:
            return []
        return sorted([(a.filename, a.st_size, a.st_mtime) for a in items if not stat.S_ISDIR(a.st_mode or 0)])

    def download(self, remote_path, local_path, progress=None):
        local_path = Path(local_path)
        local_path.parent.mkdir(parents=True, exist_ok=True)
        import paramiko
        tmp = local_path.with_name(local_path.name + ".part")
        src = self.abspath(remote_path)
        if tmp.exists():
            tmp.unlink()
        last = None
        for attempt in range(4):       # pri vypadku navaze tam, kde prenos skoncil
            s = None
            try:
                s = self.own_sftp()
                total = s.stat(src).st_size
                done = tmp.stat().st_size if tmp.exists() else 0
                with s.open(src, "rb") as rf, open(tmp, "ab") as lf:
                    rf.seek(done)
                    rf.prefetch(total - done)
                    while done < total:
                        chunk = rf.read(min(1 << 20, total - done))
                        if not chunk:
                            break
                        lf.write(chunk)
                        done += len(chunk)
                        if progress:
                            progress(done, total)
                if done >= total:
                    tmp.replace(local_path)
                    return local_path
                last = IOError("prenos skoncil predcasne (%d / %d B)" % (done, total))
            except FileNotFoundError:
                raise
            except IOError as e:
                if getattr(e, "errno", None) == 2:
                    raise
                last = e
            except (paramiko.SSHException, EOFError) as e:
                last = e
            finally:
                if s is not None:
                    try:
                        s.close()
                    except Exception:
                        pass
            self._alive_or_raise(last)
            time.sleep(1 + attempt)
        raise ClusterError("Stažení %s selhalo: %s" % (posixpath.basename(src), last))

    def run_to_file(self, cmd, local_path, timeout=3600, progress=None):
        """Prikaz na prihlasovacim uzlu, stdout primo do souboru (napr. tar davky vysledku).
        Vraci (kod, stderr, pocet bajtu)."""
        self._need()
        local_path = Path(local_path)
        local_path.parent.mkdir(parents=True, exist_ok=True)
        tr = self.client.get_transport()
        ch = tr.open_session(timeout=30)
        ch.settimeout(timeout)
        ch.exec_command(cmd)
        n = 0
        err = b""
        t_end = time.time() + timeout
        # Cist az do EOF na stdout. Exit-status muze prijit DRIV nez zbytek dat (OpenSSH na Chronosu),
        # konec podle exit_status_ready() pak usekne tar (EOFError pri rozbaleni).
        with open(local_path, "wb") as fh:
            while True:
                busy = False
                if ch.recv_stderr_ready():
                    err += ch.recv_stderr(1 << 16)
                    busy = True
                if ch.recv_ready():
                    d = ch.recv(1 << 20)
                    if d:
                        fh.write(d)
                        n += len(d)
                        if progress:
                            progress(n)
                    busy = True
                if busy:
                    continue
                if ch.eof_received or ch.closed:      # server poslal vse (buffer je prazdny)
                    break
                if time.time() > t_end:
                    ch.close()
                    raise ClusterError("Přenos nedoběhl do %d s (%d B)." % (timeout, n))
                time.sleep(0.02)
        while ch.recv_stderr_ready():
            err += ch.recv_stderr(1 << 16)
        code = ch.recv_exit_status()
        ch.close()
        return code, err.decode("utf-8", "replace"), n

    def read_bytes(self, remote_path):
        with self.sftp_lock:
            with self.sftp().open(self.abspath(remote_path), "rb") as fh:
                return fh.read()

# ======================================================================
# parsovani vystupu
# ======================================================================
def clean_shell_noise(text):
    """Bez hlasek interaktivniho bashe bez terminalu."""
    keep = [l for l in text.splitlines()
            if not re.search(r"cannot set terminal process group|no job control in this shell|"
                             r"Inappropriate ioctl|stty:", l)]
    return "\n".join(keep).strip()


NODE_RE = re.compile(r"(?<![A-Za-z0-9])(?:n|node|N|cfd|fem)[-_]?(\d{1,2})(?![0-9])")
BUSY_RE = re.compile(r"busy|alloc|used|full|obsazen|down|offline|drain|reserv|running|job|nedostup|maint", re.I)
FREE_RE = re.compile(r"free|idle|vol[nň]|available|unused|\bok\b|\bup\b|ready", re.I)


CHRONOS_RE = re.compile(r"^\s*(n\d{1,2})\s+(?:\[\s*([\d.]+)\s*\])?\s*(.*?)\s*$")


def parse_chronos(text):
    """Presny format `chronos status`:  n13  [ 0.03] available for CFD  |  n06  DEAD  |
    n03  [12.13] kaspar is running fluent_mpi.25.1  |  n02 [12.37] kaspar is connected (idle 6:52m).
    state: free (volny pro CFD) | fem (volny, ale vyhrazeny pro FEM) | dead | busy."""
    out = []
    for line in text.splitlines():
        m = CHRONOS_RE.match(line)
        if not m:
            continue
        node, load, rest = m.group(1), m.group(2), m.group(3)
        low = rest.lower()
        if low.startswith("available"):
            state = "fem" if "fem" in low and "cfd" not in low else "free"
        elif "dead" in low or "down" in low:
            state = "dead"
        else:
            state = "busy"
        out.append({"node": "n%02d" % int(node[1:]), "state": state, "line": line.strip(),
                    "load": float(load) if load else None, "who": rest})
    return out


def parse_node_status(text):
    """Stav uzlu z vypisu `chronos status`; kdyz format neni rozpoznan, odhad z obecneho textu."""
    exact = parse_chronos(text)
    if exact:
        return exact
    return _parse_generic(text)


def _parse_generic(text):
    """Odhad stavu uzlu z obecneho textoveho vypisu."""
    found = {}
    for line in text.splitlines():
        ids = NODE_RE.findall(line)
        if not ids:
            continue
        rest = NODE_RE.sub(" ", line)
        state = "?"
        m = re.search(r"load\s*(?:avg|average)?\s*[:=]?\s*([\d.]+)", rest, re.I)
        pct = re.search(r"(\d+(?:\.\d+)?)\s*%", rest)
        frac = re.search(r"\b(\d+)\s*/\s*(\d+)\b", rest)
        if BUSY_RE.search(rest) and not FREE_RE.search(rest):
            state = "busy"
        elif FREE_RE.search(rest) and not BUSY_RE.search(rest):
            state = "free"
        elif m:
            state = "free" if float(m.group(1)) < 1.0 else "busy"
        elif pct:
            state = "free" if float(pct.group(1)) < 10 else "busy"
        elif frac and int(frac.group(2)) > 0:
            a, b = int(frac.group(1)), int(frac.group(2))
            state = "free" if a in (0, b) and re.search(r"vol|free|idle", rest, re.I) else \
                ("free" if a == 0 else "busy")
        for num in ids:
            name = "n%02d" % int(num)
            prev = found.get(name)
            if prev is None or (prev["state"] == "?" and state != "?"):
                found[name] = {"node": name, "state": state, "line": line.strip()}
    return [found[k] for k in sorted(found)]
