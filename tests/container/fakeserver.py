#!/usr/bin/python3
"""Stand-in for worldserver / bnetserver in the installer test. Same ports, checks and habits, no game."""
import base64, hashlib, html, json, os, re, signal, socketserver, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
REV = "@REV@"
socketserver.TCPServer.allow_reuse_address = True
NAME = os.path.basename(sys.argv[0])
if "--version" in sys.argv:
    print(f"TrinityCore rev. {REV} 2026-01-01 (test branch)"); sys.exit()
if "@BAD@" == "yes" and NAME == "worldserver":
    print("cannot start"); sys.exit(1)
signal.signal(signal.SIGTERM, lambda *a: os._exit(0))
START = time.time()
if NAME == "bnetserver":
    s = socketserver.TCPServer(("0.0.0.0", 1119), socketserver.BaseRequestHandler); s.serve_forever()
etc = os.path.dirname(sys.argv[sys.argv.index("-c") + 1]); conf = {}
d = etc + "/worldserver.conf.d"
def load():
    for f in [etc + "/worldserver.conf"] + sorted(d + "/" + x for x in (os.listdir(d) if os.path.isdir(d) else []) if x.endswith(".conf")):
        for ln in open(f):
            m = re.match(r'\s*([\w.]+)\s*=\s*"?([^"\n]*)"?', ln)
            if m: conf[m[1]] = m[2].strip()
load()
h, port, user, pw, name = conf["LoginDatabaseInfo"].split(";")[:5]
def q(x): return subprocess.run(["mysql", "-h", h, "-P", port, "-u", user, "-N", "-B", name, "-e", x], env=dict(os.environ, MYSQL_PWD=pw), capture_output=True, text=True).stdout.strip()
def allowed(u, p):
    if not re.fullmatch(r"\w+", u): return False
    r = q(f"select hex(salt),hex(verifier) from account a join account_access x on x.AccountID=a.id where username='{u}' and SecurityLevel>=3").split()
    if not r: return False
    x = int.from_bytes(hashlib.sha1(bytes.fromhex(r[0]) + hashlib.sha1(f"{u}:{p}".upper().encode()).digest()).digest(), "little")
    return pow(7, x, int("894B645E89E1535BBDAD5B8B290650530801B18EBFBF5E8FAB3C82872A3E9BB7", 16)).to_bytes(32, "little").hex().upper() == r[1]
def command(c):
    open("commands.log", "a").write(c + "\n")
    if m := re.match(r"server (shutdown|restart) (\d+)", c):
        threading.Timer(int(m[2]), lambda: os._exit(2 if m[1] == "restart" else 0)).start()
    if c.startswith("reload config"): load()
    return {"server info": f"TrinityCore rev. {REV}\nOnline players: 3 (max: 7)", "bot population": "World bot population: medium"}.get(c.lstrip("."), "OK")
class Soap(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        u, _, p = base64.b64decode(self.headers["Authorization"][6:]).decode().partition(":")
        ok = allowed(u, p); cmd = html.unescape(re.search("<command>(.*?)</command>", body, re.S)[1]).strip()
        out = f"<result>{html.escape(command(cmd))}</result>" if ok else "<faultstring>401</faultstring>"
        self.send_response(200 if ok else 500); self.end_headers(); self.wfile.write(out.encode())
class Status(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        if self.headers.get("Connection") == "close": return  # the real one drops these
        ok = self.headers.get("Authorization") == "Bearer " + conf.get("StatusServer.Token", "")
        up = time.time() - START > 4; n = int(time.time() / 60)
        b = json.dumps({"status": "up" if up else "starting", "uptime_s": int(time.time() - START), "players": 3, "players_peak": 7,
                        "lag_ms": {"last": 2, "avg": 2 + n % 3, "peak": 9 + n % 5}} if ok else {"error": "token"}).encode()
        self.send_response(200 if ok else 401); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
if conf.get("SOAP.Enabled") == "1": threading.Thread(target=ThreadingHTTPServer((conf["SOAP.IP"], int(conf["SOAP.Port"])), Soap).serve_forever, daemon=True).start()
if conf.get("StatusServer.Token"): threading.Thread(target=ThreadingHTTPServer((conf["StatusServer.BindIP"], int(conf["StatusServer.Port"])), Status).serve_forever, daemon=True).start()
for ln in sys.stdin: command(ln.strip())
while True: time.sleep(60)
