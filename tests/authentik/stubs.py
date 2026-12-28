"""tests/authentik/stubs.py: what the extended family's Google path talks to, in the test's own container `stubs`
(tests/authentik/run.sh; stdlib only). Everything it receives goes into /tmp/stubs/*.jsonl, for gifts_check.py.

  :8000  Google, as far as Authentik's source asks it: /authorize sends the browser straight back with a code,
         /token gives a token, /userinfo the person set beforehand with /set?id=…&email=…&name=…&verified=1|0
  :80    ntfy (network alias `ntfy`): every POST, with its Authorization header's kind and the token's length only,
         its Title, Click and Actions
  :2525  SMTP: every mail (from, to, the subject decoded, its plain-text part and the HTML part's lang)
"""
import email
import email.policy
import json
import os
import re
import socketserver
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

OUT = "/tmp/stubs"
os.makedirs(OUT, exist_ok=True)
lock = threading.Lock()
person = {"id": "g-1", "sub": "g-1", "email": "someone@example.net", "name": "Someone", "verified_email": True}


def record(kind, item):
    with lock, open(f"{OUT}/{kind}.jsonl", "a") as f:
        f.write(json.dumps(item) + "\n")


class Google(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, code, body=b"", headers=()):
        self.send_response(code)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(u.query))
        if u.path == "/set":
            person.clear()
            person.update({"id": q["id"], "sub": q["id"], "email": q["email"], "name": q.get("name", q["email"]),
                           "verified_email": q.get("verified", "1") == "1"})
            self.reply(204)
        elif u.path == "/authorize":
            back = q["redirect_uri"] + ("&" if "?" in q["redirect_uri"] else "?") + urllib.parse.urlencode(
                {"code": "stub-code", "state": q.get("state", "")})
            self.reply(302, headers=[("Location", back)])
        elif u.path == "/userinfo":
            self.reply(200, json.dumps(person).encode(), [("Content-Type", "application/json")])
        else:
            self.reply(404)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path.startswith("/token"):
            body = json.dumps({"access_token": "stub-token", "token_type": "Bearer", "expires_in": 3600}).encode()
            self.reply(200, body, [("Content-Type", "application/json")])
        else:
            self.reply(404)


class Ntfy(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode(errors="replace")
        auth = self.headers.get("Authorization", "")
        record("ntfy", {"path": self.path, "auth": auth.split(" ", 1)[0], "token_len": len(auth.split(" ", 1)[-1]),
                        "title": self.headers.get("Title", ""), "click": self.headers.get("Click", ""),
                        "actions": self.headers.get("Actions", ""), "body": body})
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")


class Smtp(socketserver.StreamRequestHandler):
    def handle(self):
        say = lambda s: (self.wfile.write((s + "\r\n").encode()), self.wfile.flush())  # noqa: E731
        say("220 stub ESMTP")
        mail = {"from": "", "to": [], "subject": ""}
        while True:
            line = self.rfile.readline().decode(errors="replace").rstrip("\r\n")
            if not line:
                return
            cmd = line[:4].upper()
            if cmd == "EHLO":
                say("250-stub")
                say("250 AUTH PLAIN LOGIN")
            elif cmd == "HELO":
                say("250 stub")
            elif cmd == "AUTH":
                # any credentials: Authentik's settings come from full.env; the stub only records the mail
                parts = line.split()
                if len(parts) == 2 and parts[1].upper() == "LOGIN":
                    say("334 VXNlcm5hbWU6")
                    self.rfile.readline()
                    say("334 UGFzc3dvcmQ6")
                    self.rfile.readline()
                elif len(parts) == 2:
                    say("334 ")
                    self.rfile.readline()
                say("235 ok")
            elif cmd == "MAIL":
                mail["from"] = line.split(":", 1)[1].strip()
                say("250 ok")
            elif cmd == "RCPT":
                mail["to"].append(line.split(":", 1)[1].strip())
                say("250 ok")
            elif cmd == "DATA":
                say("354 go on")
                data = []
                while True:
                    d = self.rfile.readline().decode(errors="replace").rstrip("\r\n")
                    if d == ".":
                        break
                    data.append(d[1:] if d.startswith("..") else d)
                msg = email.message_from_string("\n".join(data) + "\n", policy=email.policy.default)
                mail["subject"] = str(msg.get("subject", ""))
                text = msg.get_body(("plain",))
                html = msg.get_body(("html",))
                mail["text"] = text.get_content() if text else ""
                lang = re.search(r'<html lang="([^"]*)"', html.get_content()) if html else None
                mail["lang"] = lang.group(1) if lang else ""
                record("mail", mail)
                mail = {"from": "", "to": [], "subject": ""}
                say("250 queued")
            elif cmd == "QUIT":
                say("221 bye")
                return
            else:
                say("250 ok")


class SmtpServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


for port, handler in ((8000, Google), (80, Ntfy)):
    s = ThreadingHTTPServer(("0.0.0.0", port), handler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
SmtpServer(("0.0.0.0", 2525), Smtp).serve_forever()
