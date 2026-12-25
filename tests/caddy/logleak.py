#!/usr/bin/env python3
"""tests/caddy/logleak.py: a calendar link's token never reaches Caddy's logs (tests/golden.sh).

A calendar link's address is its key (Gifts: /api/calendar/<token>/keepsake.ics, a guest path). Runs Caddy (CADDY,
or `caddy` on PATH) with the Caddyfile's real global `log` block and Gifts' real guest matcher, the upstream down
(Keepsake restarting: the error log writes the request), asks every spelling Caddy's path matcher lets through and
checks the whole log, every line and field: no token, while /guest is still logged readable.

    logleak.py   exit 2 when caddy is missing (golden.sh skips it with a note)
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def global_log_block() -> str:
    """The `log { ... }` block of the Caddyfile's global options, as written."""
    text = (ROOT / "Caddyfile").read_text()
    m = re.search(r"(?ms)^\{\n(.*?)^\}\n", text)
    assert m, "Caddyfile: no global options block"
    log = re.search(r"(?ms)^\tlog \{\n.*?^\t\}\n", m.group(1))
    assert log, "Caddyfile: no log block in the global options"
    return log.group(0)


def guest_matcher() -> str:
    line = re.search(r"(?m)^\s*(@keepsake_guest path .*)$", (ROOT / "caddy/components/gifts/sites.caddy").read_text())
    assert line and "/api/calendar/" in line.group(1), "gifts/sites.caddy: no @keepsake_guest matcher with calendar links"
    return line.group(1)


def free_ports(n: int) -> list[int]:
    socks = [socket.socket() for _ in range(n)]
    for s in socks:
        s.bind(("127.0.0.1", 0))
    ports = [s.getsockname()[1] for s in socks]
    for s in socks:
        s.close()
    return ports


def ask(port: int, path: str) -> int:
    """One raw request (the path exactly as given), its status."""
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(f"GET {path} HTTP/1.1\r\nHost: gifts.example.org\r\nConnection: close\r\n\r\n".encode())
        data = b""
        while chunk := s.recv(65536):
            data += chunk
    return int(data.split(b" ", 2)[1])


def main() -> int:
    caddy = os.environ.get("CADDY") or shutil.which("caddy")
    if not caddy:
        print("logleak.py: caddy not found (CADDY or PATH)", file=sys.stderr)
        return 2
    token = secrets.token_hex(32)
    t = token
    # Every spelling the guest matcher lets through (Caddy decodes and cleans the path before matching), and a few
    # it doesn't: none may leave the token, or most of it, in any log line
    spellings = [
        f"/api/calendar/{t}/keepsake.ics", f"/API/CALENDAR/{t}/KEEPSAKE.ICS", f"//api//calendar//{t}//keepsake.ics",
        f"/api/%63alendar/{t}/keepsake.ics", f"/%61pi/calendar/{t}/keepsake.ics", f"/api%2Fcalendar/{t}/keepsake.ics",
        f"/api%2fcalendar/{t}/keepsake.ics", f"/api/calendar%2F{t}/keepsake.ics", f"/api/./calendar/{t}/keepsake.ics",
        f"/api/calendar/./{t}/keepsake.ics", f"/api/calendar/%{ord(t[0]):02x}{t[1:]}/keepsake.ics",
        f"/api/calendar/{t}/keepsake.ics?x=1", f"/x/../api/calendar/{t}/keepsake.ics",
        f"/api/calendar/{t}/%6beepsake.ics", f"/Api/Calendar/{t}/keepsake%2Eics",
    ]
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        port, down = free_ports(2)   # nothing listens on `down`: the upstream is down
        (tmp / "Caddyfile").write_text(
            "{\n\tadmin off\n\tauto_https off\n\tpersist_config off\n" + global_log_block() + "}\n"
            f"http://:{port} {{\n\tbind 127.0.0.1\n\troute {{\n\t\t{guest_matcher()}\n"
            f"\t\thandle @keepsake_guest {{\n\t\t\treverse_proxy 127.0.0.1:{down}\n\t\t}}\n"
            "\t\thandle {\n\t\t\trespond \"authentik\" 401\n\t\t}\n\t}\n}\n")
        env = dict(HOME=str(tmp), XDG_DATA_HOME=str(tmp / "xdg"), XDG_CONFIG_HOME=str(tmp / "xdg"), PATH=os.environ["PATH"])
        log = tmp / "caddy.log"
        with log.open("wb") as out:
            proc = subprocess.Popen([caddy, "run", "--config", str(tmp / "Caddyfile"), "--adapter", "caddyfile"],
                                    cwd=tmp, env=env, stdout=out, stderr=subprocess.STDOUT)
            try:
                for _ in range(100):
                    try:
                        socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                        break
                    except OSError:
                        if proc.poll() is not None:
                            break
                        time.sleep(0.1)
                else:
                    raise SystemExit("logleak.py: caddy did not start")
                if proc.poll() is not None:
                    print(log.read_text(), file=sys.stderr)
                    raise SystemExit("logleak.py: caddy exited")
                statuses = {p: ask(port, p) for p in spellings}
                guest = ask(port, "/guest")
                time.sleep(0.3)   # the last error lines
            finally:
                proc.terminate()
                proc.wait(timeout=10)
        text = log.read_text()
    failed = []
    # The matcher let the usual spellings through (502: the upstream is down), so they reached the error log
    for p in spellings[:10]:
        if statuses[p] != 502:
            failed.append(f"{statuses[p]} (not the guest path, so not tested) {p.replace(t, '<token>')}")
    if guest != 502:
        failed.append(f"/guest answered {guest}, not 502")
    # Anywhere in any line: the token, most of it (a spelling encodes its first character), in any case
    low = text.lower()
    for needle in (t, t[1:], t[-24:]):
        if needle in low:
            failed.append("the token is in the log: " + next(line for line in text.splitlines() if needle in line.lower()))
            break
    if '"uri":"/guest"' not in text:
        failed.append("/guest is not in the error log as itself")
    if failed:
        print("✗ logleak.py: a calendar link's token in Caddy's logs\n  " + "\n  ".join(failed), file=sys.stderr)
        return 1
    print(f"✓ logleak.py: {len(spellings)} spellings of a calendar link, no token in Caddy's log; /guest logged as itself")
    return 0


if __name__ == "__main__":
    sys.exit(main())
