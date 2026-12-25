"""Private launcher for the four pinned files. Invoked only by engine.py."""
import argparse
import csv
import hashlib
import os
from pathlib import Path
import random
import resource
import runpy
import signal
import socket
import stat
import sys
import threading
import time
import zlib

ROOT = Path(__file__).resolve().parent
SRC = ROOT.parent / "src" / "rjdap"
IP = "127.0.0.1"
DIGESTS = {
    "server.py": "e9bbbe4a38368ecf235db4759a1031157ca46dee69405dc598c586fba467f765",
    "worker.py": "ab3396e91db95e66033660956d66679f8ce519d6f43a4502e46403a9f67af279",
    "protocol.py": "87539e1d6ed0613e143b46568758137eef3cc671985b806cae1be4a772407b1a",
    "logger.py": "6893fb7087eec2f7a2c5a2a2390d7c31cdfeaa6ce91c20d7c0f649a6980a82c9",
}


def cap(key, maximum):
    soft, hard = resource.getrlimit(key)
    value = min([maximum] + [x for x in (soft, hard) if x != resource.RLIM_INFINITY])
    resource.setrlimit(key, (value, value))


def main():
    if os.geteuid() == 0 or not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode):
        raise SystemExit("Refusing unguarded launch")
    signal.alarm(135)
    cap(resource.RLIMIT_CPU, 10)
    cap(resource.RLIMIT_FSIZE, 2 * 1024 * 1024)
    cap(resource.RLIMIT_NOFILE, 64)
    cap(resource.RLIMIT_CORE, 0)
    role, fd, peer_ports, *args = sys.argv[1:]
    out = Path.cwd()
    if (role not in ("server", "worker") or ROOT.resolve() != ROOT or
            out.parent != ROOT / "runs" or SRC.resolve() != SRC or
            not set(DIGESTS).issubset(p.name for p in SRC.iterdir())):
        raise SystemExit("Unexpected role, workspace or missing source")
    for name, digest in DIGESTS.items():
        p = SRC / name
        if (p.is_symlink() or not stat.S_ISREG(p.stat().st_mode) or
                p.stat().st_size > 20000 or hashlib.sha256(p.read_bytes()).hexdigest() != digest):
            raise SystemExit("Source integrity check failed: " + name)
    peers = {(IP, int(port)) for port in peer_ports.split(",")}
    if not 1 <= len(peers) <= 4:
        raise SystemExit("Unexpected peer list")

    class Endpoint(socket.socket):
        def bind(self, address):
            # Already bound by the parent, with no time-of-check port race.
            if address != self.getsockname():
                raise PermissionError("Unexpected bind")

        def sendto(self, data, address):
            if address not in peers or len(data) > 528:
                raise PermissionError("Unexpected peer or oversize project datagram")
            return super().sendto(data, address)

        def recvfrom(self, size, flags=0):
            data, addr = super().recvfrom(size, flags)
            if addr not in peers:
                raise PermissionError("Unexpected local source")
            return data, addr

    endpoint = Endpoint(fileno=int(fd))
    if (endpoint.family != socket.AF_INET or endpoint.type != socket.SOCK_DGRAM or
            endpoint.getsockname()[0] != IP):
        raise SystemExit("Requires inherited IPv4 loopback UDP")
    used = False

    def take_socket(family, kind):
        nonlocal used
        if used or (family, kind) != (socket.AF_INET, socket.SOCK_DGRAM):
            raise PermissionError("Only one pre-bound UDP socket per child")
        used = True
        return endpoint

    allowed = ({"server_packets.csv", "server_metrics.csv"} if role == "server" else
               {f"worker_{int(args[0])}_{suffix}.csv" for suffix in ("packets", "metrics")})

    def guard(event, fields):
        if event == "socket.sendto":
            if fields[0] is not endpoint or fields[1] not in peers:
                raise PermissionError("Unexpected destination")
        elif event.startswith(("socket.", "subprocess.", "os.exec", "os.spawn", "os.posix_spawn",
                               "os.fork", "os.system", "os.remove", "os.rename", "os.rmdir",
                               "os.chmod", "os.link", "os.symlink", "os.chdir")):
            raise PermissionError(event)
        elif event == "os.mkdir" and Path(fields[0]).resolve() != out:
            raise PermissionError("Output directory only")
        elif event == "open":
            path, _, flags = fields
            if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                if not isinstance(path, (str, bytes)) or Path(os.fsdecode(path)).resolve() not in targets:
                    raise PermissionError("Unexpected write")

    targets = {out / name for name in allowed}
    if any(p.exists() or p.is_symlink() for p in targets):
        raise SystemExit("Refusing to replace metrics")
    socket.socket = take_socket
    sys.addaudithook(guard)
    # Line buffering helps preserve packet rows if the crash demo kills the worker.
    import builtins
    normal_open = builtins.open
    def logged_open(path, mode="r", *more, **kw):
        if isinstance(path,(str,os.PathLike)) and mode=="w" and Path(path).name.endswith("_packets.csv"):
            kw["buffering"] = 1
        return normal_open(path, mode, *more, **kw)
    builtins.open = logged_open
    # Supplemental RSS watchdog, not an OS memory sandbox.
    def watch():
        while True:
            limit = 192 * 1024 * (1024 if sys.platform == "darwin" else 1)
            if resource.getrusage(resource.RUSAGE_SELF).ru_maxrss > limit:
                os._exit(90)
            time.sleep(0.25)

    threading.Thread(target=watch, daemon=True).start()
    # Keep the import path isolated. Only the pinned local dependencies are loaded.
    import importlib.util
    for mod in ("protocol","logger"):
        spec=importlib.util.spec_from_file_location(mod,SRC/(mod+".py"))
        instance=importlib.util.module_from_spec(spec)
        sys.modules[mod]=instance
        spec.loader.exec_module(instance)
    script = str(SRC / (role + ".py"))
    sys.argv = [script, *args, "--out", str(out)]
    runpy.run_path(script, run_name="__main__")


if __name__ == "__main__":
    main()
