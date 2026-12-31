#!/usr/bin/env python3
"""Forever Panel: a small web panel for a WoW Forever (ForeverCore) server.

Standard library only (no pip). Talks to:
  * the worldserver's SOAP port (127.0.0.1) to run GM/console commands
  * the worldserver's read-only status endpoint (127.0.0.1)
  * MySQL through the `mysql` command line client, with the login from worldserver.conf
  * systemd (`systemctl start/stop/restart`, allowed by a polkit rule)

Run `python3 panel.py --help` for the command line. install.sh sets everything up.
"""

import base64
import getpass
import hashlib
import hmac
import html
import http.client
import json
import os
import re
import secrets
import shlex
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"
# Settings, graphs, logs and backups live here (install.sh: /var/lib/forever-panel).
DATA = Path(os.environ.get("FOREVER_PANEL_DATA") or HERE).resolve()
CONFIG_PATH = DATA / "panel.json"
DB_PATH = DATA / "metrics.db"

DEFAULTS = {
    "bind_ip": "127.0.0.1",
    "port": 8090,
    "password_hash": "",
    "soap_url": "http://127.0.0.1:7878/",
    "soap_user": "PANEL",
    "soap_pass": "",
    "status_url": "http://127.0.0.1:8087/status",
    "status_token": "",
    "server_dir": "",               # the install prefix: has bin/, etc/ and logs/
    "world_unit": "forever-world.service",
    "bnet_unit": "forever-bnet.service",
    "sample_seconds": 15,
    "keep_days": 7,
    # Updates tab: hidden unless source_dir and build_dir are set
    "source_dir": "",
    "build_dir": "",
    "upstream_remote": "origin",
    "upstream_branch": "forever",
    "backup_dir": "",               # empty = "backups" in the data folder
    "keep_backups": 4,
    "build_jobs": 2,
    "update_auto_check": True,      # check for updates once a week
    "update_check_weekday": 0,      # 0 = Monday ... 6 = Sunday
    "update_check_hour": 5,         # local server time
    "update_auto_install": False,   # also install a clean update after the weekly check
    "update_install_delay": 300,    # in-game countdown (seconds) for automatic installs
}


def load_config():
    cfg = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        cfg.update(json.loads(CONFIG_PATH.read_text()))
    return cfg


def save_config(cfg):
    tmp = CONFIG_PATH.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(cfg, f, indent=2)
    tmp.replace(CONFIG_PATH)


CFG = load_config()
SERVER = Path(CFG["server_dir"])
CONF_MAIN = SERVER / "etc/worldserver.conf"
CONF_DIR = SERVER / "etc/worldserver.conf.d"
CONF_LOCAL = CONF_DIR / "zz-9-local.conf"
UNITS = {"world": CFG["world_unit"], "bnet": CFG["bnet_unit"]}
BACKUPS = Path(CFG["backup_dir"] or DATA / "backups")
BOT_EMAIL = "%@PLAYERBOT-V2.LOCAL"


def log_dir():
    d = effective_conf().get("LogsDir", ("", ""))[0]
    p = Path(d) if d else SERVER / "logs"
    return p if p.is_absolute() else SERVER / "bin" / p


def features():
    """Which optional parts this server has; the page hides the others."""
    return {"bots": (CONF_DIR / "playerbot.conf").exists() or (CONF_DIR / "playerbot.conf.dist").exists(),
            "updates": bool(CFG["source_dir"] and CFG["build_dir"])}


# ----------------------------------------------------------------- passwords

def hash_password(pw):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 300_000)
    return "pbkdf2$300000$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def check_password(pw, stored):
    try:
        _, rounds, salt, dk = stored.split("$")
        got = hashlib.pbkdf2_hmac("sha256", pw.encode(), base64.b64decode(salt), int(rounds))
        return hmac.compare_digest(got, base64.b64decode(dk))
    except Exception:
        return False


# ----------------------------------------------------------------- MySQL

DB_KEYS = {"auth": "LoginDatabaseInfo", "characters": "CharacterDatabaseInfo",
           "world": "WorldDatabaseInfo", "hotfixes": "HotfixDatabaseInfo"}


def db_info(kind):
    """Login for one database, as the worldserver has it: "host;port;user;password;name[;ssl]"."""
    raw = effective_conf().get(DB_KEYS[kind], ("", ""))[0]
    parts = raw.split(";")
    if len(parts) < 5:
        raise RuntimeError(f"{DB_KEYS[kind]} not found in {CONF_MAIN}")
    host, port, user, pw, name = parts[:5]
    if not re.fullmatch(r"[A-Za-z0-9_$-]+", name):
        raise RuntimeError(f"unexpected database name in {DB_KEYS[kind]}")
    # TrinityCore: host "." means "use the socket whose path is in the port field"
    where = ["--socket", port] if host == "." else ["-h", "127.0.0.1" if host == "localhost" else host, "-P", port]
    return {"args": ["-u", user, *where], "password": pw, "name": name}


def mysql(info, *args, stdin=None):
    out = subprocess.run(["mysql", *info["args"], *args], capture_output=True, text=True, input=stdin,
                         env=dict(os.environ, MYSQL_PWD=info["password"]), timeout=20)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip())
    return out.stdout


def sql(query):
    """Run a read query; returns a list of dicts. {A} and {C} stand for the auth and characters databases."""
    auth = db_info("auth")
    query = query.replace("{A}", f"`{auth['name']}`").replace("{C}", f"`{db_info('characters')['name']}`")
    lines = mysql(auth, "--batch", "--raw", "-e", query).splitlines()
    if not lines:
        return []
    head = lines[0].split("\t")
    return [dict(zip(head, ln.split("\t"))) for ln in lines[1:]]


def sql_str(value):
    """Quote a string for SQL (only used for validated, simple values)."""
    return "'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"


# ----------------------------------------------------------------- SOAP

SOAP_BODY = """<?xml version="1.0" encoding="utf-8"?>
<SOAP-ENV:Envelope xmlns:SOAP-ENV="http://schemas.xmlsoap.org/soap/envelope/"
 xmlns:ns1="urn:TC"><SOAP-ENV:Body><ns1:executeCommand><command>{cmd}</command>
</ns1:executeCommand></SOAP-ENV:Body></SOAP-ENV:Envelope>"""

SOAP_LOCK = threading.Lock()


def soap(cmd, timeout=30):
    """Run a console command on the worldserver. Returns (ok, text)."""
    if not CFG["soap_pass"]:
        return False, "SOAP is not set up (no soap_pass in panel.json)."
    body = SOAP_BODY.format(cmd=html.escape(cmd)).encode()
    auth = base64.b64encode(f'{CFG["soap_user"]}:{CFG["soap_pass"]}'.encode()).decode()
    req = urllib.request.Request(CFG["soap_url"], data=body, method="POST", headers={
        "Content-Type": "text/xml; charset=utf-8", "Authorization": "Basic " + auth})
    try:
        with SOAP_LOCK, urllib.request.urlopen(req, timeout=timeout) as r:
            text = r.read().decode("utf-8", "replace")
        ok = True
    except urllib.error.HTTPError as e:
        text, ok = e.read().decode("utf-8", "replace"), False
    except Exception as e:
        return False, f"Worldserver not reachable: {e}"
    m = re.search(r"<result>(.*?)</result>", text, re.S) or re.search(r"<faultstring>(.*?)</faultstring>", text, re.S)
    out = html.unescape(m.group(1)) if m else text
    return ok, out.strip()


# ----------------------------------------------------------------- status

def world_status():
    if not CFG["status_token"]:
        return None
    # http.client, not urllib: urllib sends "Connection: close", and the worldserver then
    # usually drops the connection without answering.
    url = urlparse(CFG["status_url"])
    con = http.client.HTTPConnection(url.hostname, url.port or 80, timeout=3)
    try:
        con.request("GET", url.path or "/status", headers={"Authorization": "Bearer " + CFG["status_token"]})
        r = con.getresponse()
        try:
            return json.loads(r.read())
        except ValueError:
            return {"status": f"http {r.status}"}
    except Exception:
        return None
    finally:
        con.close()


def unit_info(unit):
    out = subprocess.run(["systemctl", "show", unit, "--no-pager",
                          "-p", "ActiveState,SubState,NRestarts,ActiveEnterTimestamp,MainPID"],
                         capture_output=True, text=True, timeout=10).stdout
    info = dict(ln.split("=", 1) for ln in out.splitlines() if "=" in ln)
    return {"active": info.get("ActiveState"), "sub": info.get("SubState"),
            "restarts": int(info.get("NRestarts") or 0), "since": info.get("ActiveEnterTimestamp"),
            "pid": int(info.get("MainPID") or 0)}


def pid_of(name):
    out = subprocess.run(["pgrep", "-u", str(os.getuid()), "-x", name], capture_output=True, text=True).stdout.split()
    return int(out[0]) if out else 0


def proc_times(pid):
    try:
        f = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        rss = int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
        return int(f[11]) + int(f[12]), rss
    except Exception:
        return None, 0


def cpu_total():
    v = [int(x) for x in Path("/proc/stat").read_text().splitlines()[0].split()[1:]]
    return sum(v), v[3] + v[4]


def mem_info():
    m = {}
    for ln in Path("/proc/meminfo").read_text().splitlines():
        k, v = ln.split(":")
        m[k] = int(v.split()[0]) * 1024
    return m["MemTotal"], m["MemTotal"] - m["MemAvailable"]


def online_counts():
    rows = sql(f"""SELECT COALESCE(SUM(b.email LIKE '{BOT_EMAIL}'),0) bots,
                          COALESCE(SUM(b.email IS NULL OR b.email NOT LIKE '{BOT_EMAIL}'),0) players
                   FROM {{C}}.characters c JOIN {{A}}.account a ON a.id=c.account
                   LEFT JOIN {{A}}.battlenet_accounts b ON b.id=a.battlenet_account
                   WHERE c.online=1""")
    return int(rows[0]["bots"]), int(rows[0]["players"])


# ----------------------------------------------------------------- metrics sampler

LATEST = {}


def db():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.execute("""CREATE TABLE IF NOT EXISTS m (t INTEGER PRIMARY KEY, players INT, bots INT,
                   lag_avg REAL, lag_peak REAL, wcpu REAL, wmem REAL, cpu REAL, mem REAL, load1 REAL)""")
    return con


def sampler():
    prev_total, prev_idle = cpu_total()
    prev_proc = (0, None)
    con = db()
    last_prune = 0
    while True:
        time.sleep(CFG["sample_seconds"])
        try:
            total, idle = cpu_total()
            dt = max(total - prev_total, 1)
            cpu = 100.0 * (1 - (idle - prev_idle) / dt)
            ncpu = os.cpu_count() or 1
            pid = pid_of("worldserver")
            ticks, rss = proc_times(pid) if pid else (None, 0)
            wcpu = None
            if ticks is not None and prev_proc[0] == pid and prev_proc[1] is not None:
                wcpu = 100.0 * (ticks - prev_proc[1]) / dt * ncpu  # % of one core
            prev_proc = (pid, ticks)
            prev_total, prev_idle = total, idle
            mtot, mused = mem_info()
            st = world_status() if pid else None
            try:
                bots, players = online_counts() if pid else (0, 0)
            except Exception:
                bots, players = None, None
            lag = (st or {}).get("lag_ms") or {}
            row = dict(t=int(time.time()), players=players, bots=bots, lag_avg=lag.get("avg"),
                       lag_peak=lag.get("peak"), wcpu=wcpu, wmem=rss / 2**20 if rss else None,
                       cpu=cpu, mem=100.0 * mused / mtot, load1=os.getloadavg()[0])
            LATEST.update(row, status=st, mem_total=mtot, mem_used=mused)
            con.execute("INSERT OR REPLACE INTO m VALUES (:t,:players,:bots,:lag_avg,:lag_peak,:wcpu,:wmem,:cpu,:mem,:load1)", row)
            con.commit()
            if time.time() - last_prune > 3600:
                con.execute("DELETE FROM m WHERE t < ?", (int(time.time()) - CFG["keep_days"] * 86400,))
                con.commit()
                last_prune = time.time()
        except Exception as e:  # keep sampling no matter what
            print("sampler:", e, file=sys.stderr, flush=True)


# ----------------------------------------------------------------- updates
# Checking is done here (git fetch + compare). Installing runs update.sh, which writes its progress to
# update-state.json and its output to update.log in the data folder. Nothing is ever pushed.

UPDATE_SH = HERE / "update.sh"
UPDATE_STATE = DATA / "update-state.json"
UPDATE_PREV = DATA / "update-prev.json"
UPDATE_CHECK = DATA / "update-check.json"
UPDATE_LOG = DATA / "update.log"
UPDATE_LOCK = threading.Lock()
UPDATE_PROC = {"p": None}
NEXT_CHECK = {"t": 0}
BUSY_PHASES = ("checking", "backup", "merging", "building", "countdown", "stopping", "installing", "starting")
DANGER_PHASES = ("stopping", "installing", "starting")  # servers may be down if the job dies here


def git(*args, timeout=60):
    r = subprocess.run(["git", "-C", CFG["source_dir"], *args], capture_output=True, text=True, timeout=timeout)
    if r.returncode not in (0, 1):
        raise RuntimeError((r.stderr or r.stdout).strip() or f"git {args[0]} failed")
    return r


def read_json(path, default=None):
    try:
        return json.loads(path.read_text())
    except Exception:
        return default


def job_state():
    st = read_json(UPDATE_STATE, {}) or {}
    pid = st.get("pid")
    alive = False
    if pid:
        try:
            alive = "update.sh" in Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace")
        except OSError:
            alive = False
    st["running"] = alive and st.get("phase") in BUSY_PHASES
    if not alive and st.get("phase") in BUSY_PHASES:
        st["phase"], st["detail"] = "interrupted", f"stopped unexpectedly during '{st.get('phase')}'"
    return st


def installed_commit():
    """The commit the installed build was made from (what really runs, not what is checked out).
    Asks bnetserver: it is from the same build and answers at once, worldserver takes about 20 s."""
    r = subprocess.run([str(SERVER / "bin/bnetserver"), "--version"], capture_output=True, text=True, timeout=20)
    m = re.search(r"rev\. ([0-9a-f]{7,40})", r.stdout + r.stderr)
    if not m:
        raise RuntimeError("could not tell which version is installed (bnetserver --version)")
    return m.group(1)


def check_updates():
    """git fetch upstream and work out what is new. Saves and returns the result."""
    up = f"{CFG['upstream_remote']}/{CFG['upstream_branch']}"
    out = {"checked_at": int(time.time()), "upstream_branch": CFG["upstream_branch"], "error": None}
    try:
        f = git("fetch", "--quiet", CFG["upstream_remote"], CFG["upstream_branch"], timeout=300)
        if f.returncode != 0:
            raise RuntimeError(f.stderr.strip() or "git fetch failed")
        fmt = "--format=%h\t%cs\t%s"
        have = installed_commit()
        out["local"] = dict(zip(("sha", "date", "subject"), git("log", "-1", fmt, have).stdout.strip().split("\t", 2)))
        out["local"]["branch"] = git("branch", "--show-current").stdout.strip()
        out["upstream"] = dict(zip(("sha", "date", "subject"), git("log", "-1", fmt, up).stdout.strip().split("\t", 2)))
        out["up_to_date"] = git("merge-base", "--is-ancestor", up, have).returncode == 0
        # merged into the source but not installed: an earlier update did not finish
        out["resume"] = not out["up_to_date"] and git("merge-base", "--is-ancestor", up, "HEAD").returncode == 0
        out["commits"] = []
        out["clean_merge"] = True
        out["new_client_builds"] = []
        if not out["up_to_date"]:
            log = git("log", "--first-parent", fmt, f"{have}..{up}").stdout.strip().splitlines()
            out["commits"] = [dict(zip(("sha", "date", "subject"), ln.split("\t", 2))) for ln in log[:100]]
            out["commit_count"] = len(log)
            mt = subprocess.run(["git", "-C", CFG["source_dir"], "merge-tree", "--write-tree", "--name-only", "HEAD", up],
                                capture_output=True, text=True, timeout=120)
            out["clean_merge"] = mt.returncode == 0
            if mt.returncode == 1:
                out["conflicts"] = [ln for ln in mt.stdout.splitlines()[1:] if ln and not ln.startswith("Auto-merging")][:30]
            names = git("diff", "--name-only", have, up, "--", "sql").stdout
            out["new_client_builds"] = sorted(set(re.findall(r"_auth_classic_(\d{5})\.sql", names)))
            out["sql_files"] = len([n for n in names.splitlines() if n.endswith(".sql")])
        # a half-done merge from an interrupted update is cleaned up by update.sh, so it doesn't count
        half_merged = (read_json(UPDATE_STATE, {}) or {}).get("phase") == "merging"
        out["dirty"] = not half_merged and bool(git("status", "--porcelain", "--untracked-files=no").stdout.strip())
    except Exception as e:
        out["error"] = str(e)
    UPDATE_CHECK.write_text(json.dumps(out, indent=1))
    return out


def start_update_job(action, delay):
    with UPDATE_LOCK:
        if not features()["updates"]:
            raise ValueError("updates are not set up (no source folder)")
        # poll(): the job may not have written its first state yet
        if job_state().get("running") or (UPDATE_PROC["p"] is not None and UPDATE_PROC["p"].poll() is None):
            raise ValueError("an update is already running")
        if not UPDATE_SH.exists():
            raise RuntimeError("update.sh is missing next to panel.py")
        log = open(UPDATE_LOG, "a")
        log.write(f"\n\n##### {time.strftime('%Y-%m-%d %H:%M:%S')}  {action} (countdown {delay}s)\n")
        log.flush()
        env = dict(os.environ, FOREVER_PANEL_DATA=str(DATA))
        UPDATE_PROC["p"] = subprocess.Popen(["bash", str(UPDATE_SH), action, str(int(delay))], stdout=log,
                                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                            cwd=str(HERE), env=env, start_new_session=True)
        log.close()
        for _ in range(50):  # until the script has written its first state, so the page shows this run
            if UPDATE_PROC["p"].poll() is not None or (read_json(UPDATE_STATE, {}) or {}).get("pid") == UPDATE_PROC["p"].pid:
                break
            time.sleep(0.1)


def next_auto_check(now=None):
    """Next weekly check time (epoch) from the configured weekday/hour."""
    now = now or time.time()
    lt = time.localtime(now)
    days = (int(CFG["update_check_weekday"]) - lt.tm_wday) % 7
    t = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + days, int(CFG["update_check_hour"]), 0, 0, 0, 0, -1))
    if t <= now:
        t = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + days + 7, int(CFG["update_check_hour"]), 0, 0, 0, 0, -1))
    return t


def updater():
    """Weekly check (and optional install); also recovers servers if an update job died mid-install."""
    st = read_json(UPDATE_STATE, {}) or {}
    if st.get("phase") in BUSY_PHASES and not job_state().get("running"):
        try:
            if st["phase"] in DANGER_PHASES:
                print("updater: an update was interrupted while the servers were down; recovering", file=sys.stderr, flush=True)
                start_update_job("recover", 0)
            else:
                check_updates()  # so the page shows the unfinished update
        except Exception as e:
            print("updater:", e, file=sys.stderr, flush=True)
    NEXT_CHECK["t"] = next_auto_check()
    while True:
        time.sleep(60)
        if UPDATE_PROC["p"] is not None and UPDATE_PROC["p"].poll() is not None:
            UPDATE_PROC["p"] = None  # finished: refresh what the page shows
            check_updates()
        if time.time() < NEXT_CHECK["t"]:
            continue
        NEXT_CHECK["t"] = next_auto_check(time.time() + 60)
        if not CFG.get("update_auto_check"):
            continue
        try:
            res = check_updates()
            print(f"updater: weekly check: up_to_date={res.get('up_to_date')} error={res.get('error')}", file=sys.stderr, flush=True)
            if (CFG.get("update_auto_install") and not res.get("error") and not res.get("up_to_date")
                    and res.get("clean_merge") and not res.get("dirty")):
                start_update_job("install", int(CFG.get("update_install_delay", 300)))
        except Exception as e:
            print("updater:", e, file=sys.stderr, flush=True)


# ----------------------------------------------------------------- settings

# key, label, kind, group, live?  (live = applied by ".reload config" without a restart)
SETTINGS = [
    ("Rate.XP.Kill", "XP from kills", "float", "Experience", True),
    ("Rate.XP.Quest", "XP from quests", "float", "Experience", True),
    ("Rate.XP.Explore", "XP from exploring", "float", "Experience", True),
    ("Rate.XP.DungeonKill", "XP from dungeon kills", "float", "Experience", True),
    ("Rate.Rest.InGame", "Rested XP (in game)", "float", "Experience", True),
    ("Rate.Rest.Offline.InTavernOrCity", "Rested XP (offline, inn/city)", "float", "Experience", True),
    ("Rate.Rest.Offline.InWilderness", "Rested XP (offline, wilderness)", "float", "Experience", True),
    ("Rate.Drop.Money", "Money drops", "float", "Loot", True),
    ("Rate.Drop.Item.Poor", "Grey items", "float", "Loot", True),
    ("Rate.Drop.Item.Normal", "White items", "float", "Loot", True),
    ("Rate.Drop.Item.Uncommon", "Green items", "float", "Loot", True),
    ("Rate.Drop.Item.Rare", "Blue items", "float", "Loot", True),
    ("Rate.Drop.Item.Epic", "Epic items", "float", "Loot", True),
    ("Rate.Drop.Item.Legendary", "Legendary items", "float", "Loot", True),
    ("Rate.Quest.Money.Reward", "Quest money", "float", "Loot", True),
    ("Rate.Reputation.Gain", "Reputation gain", "float", "Progress", True),
    ("Rate.Honor", "Honor", "float", "Progress", True),
    ("SkillGain.Crafting", "Crafting skill-ups per success", "int", "Progress", True),
    ("SkillGain.Gathering", "Gathering skill-ups per success", "int", "Progress", True),
    ("SkillChance.Orange", "Skill-up chance, orange recipe (%)", "int", "Progress", True),
    ("SkillChance.Yellow", "Skill-up chance, yellow recipe (%)", "int", "Progress", True),
    ("SkillChance.Green", "Skill-up chance, green recipe (%)", "int", "Progress", True),
    ("Rate.Mining.Amount", "Ore per mining node", "float", "Progress", True),
    ("Rate.RepairCost", "Repair cost", "float", "Gameplay", True),
    ("Rate.MoveSpeed", "Player move speed", "float", "Gameplay", True),
    ("Rate.Health", "Health regen", "float", "Gameplay", True),
    ("Rate.Mana", "Mana regen", "float", "Gameplay", True),
    ("Rate.Damage.Fall", "Fall damage", "float", "Gameplay", True),
    ("Rate.Creature.HP.Normal", "Normal mob health", "float", "Creatures", True),
    ("Rate.Creature.HP.Elite", "Elite mob health", "float", "Creatures", True),
    ("Rate.Creature.Damage.Normal", "Normal mob damage", "float", "Creatures", True),
    ("Rate.Creature.Damage.Elite", "Elite mob damage", "float", "Creatures", True),
    ("Rate.Creature.Aggro", "Aggro radius", "float", "Creatures", True),
    ("Instance.IgnoreRaid", "Enter raids solo", "bool", "Raids & instances", True),
    ("Instance.IgnoreAttunement", "No raid attunement", "bool", "Raids & instances", True),
    ("Instance.BindOnEntry", "Saved to raid on entry", "bool", "Raids & instances", True),
    ("Instance.PersistRaidTrash", "Raid trash stays dead", "bool", "Raids & instances", True),
    ("Instance.MoltenCoreSkipRunes", "MC: skip runes", "bool", "Raids & instances", True),
    ("Instance.AhnQirajGatesOpen", "AQ gates open", "bool", "Raids & instances", True),
    ("Playerbot.Lfg.Enable", "Bots fill Group Finder", "bool", "Bots", True),
    ("Playerbot.Lfg.BotFillSeconds", "Wait before bots fill (s)", "int", "Bots", True),
    ("AuctionHouseBot.Seller.Enabled", "Auction house seller bot", "bool", "Bots", False),
    ("AuctionHouseBot.Buyer.Enabled", "Auction house buyer bot", "bool", "Bots", False),
    ("MaxPlayerLevel", "Max player level", "int", "Server", False),
    ("AllowTwoSide.Interaction.Group", "Cross-faction groups", "bool", "Server", True),
    ("AllowTwoSide.Interaction.Guild", "Cross-faction guilds", "bool", "Server", True),
]
SETTING_KEYS = {s[0]: s for s in SETTINGS}
BOT_SIZES = ["Off", "Low", "Normal", "High"]
LINE_RE = re.compile(r"^\s*([A-Za-z0-9_.]+)\s*=\s*(.*?)\s*$")


def conf_files():
    files = [CONF_MAIN]
    if CONF_DIR.is_dir():
        files += sorted(p for p in CONF_DIR.iterdir() if p.suffix == ".conf")
    return files


def effective_conf():
    """Values as the worldserver sees them: main file, then conf.d in name order (last wins)."""
    vals = {}
    for f in conf_files():
        for ln in f.read_text(errors="replace").splitlines():
            if ln.lstrip().startswith(("#", "[")):
                continue
            m = LINE_RE.match(ln)
            if m:
                vals[m.group(1)] = (m.group(2).strip('"'), f.name)
    return vals


def read_local():
    vals = {}
    if CONF_LOCAL.exists():
        for ln in CONF_LOCAL.read_text().splitlines():
            m = LINE_RE.match(ln)
            if m and not ln.lstrip().startswith("#"):
                vals[m.group(1)] = m.group(2)
    return vals


def write_local(vals):
    lines = ["[worldserver]",
             "# Your own settings, read last so they win. Written by the Forever Panel;",
             "# you may also edit it by hand (the panel keeps every key it finds here).",
             f"# Last change: {time.strftime('%Y-%m-%d %H:%M:%S')}", ""]
    lines += [f"{k} = {v}" for k, v in sorted(vals.items())]
    tmp = CONF_LOCAL.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n")
    if CONF_LOCAL.exists():
        (CONF_DIR / "zz-9-local.conf.bak").write_text(CONF_LOCAL.read_text())
    tmp.replace(CONF_LOCAL)


def validate(kind, value):
    v = str(value).strip()
    if kind == "bool":
        if v not in ("0", "1"):
            raise ValueError("must be 0 or 1")
    elif kind == "int":
        if not re.fullmatch(r"\d{1,7}", v):
            raise ValueError("must be a whole number")
    elif kind == "float":
        if not re.fullmatch(r"\d{1,5}(\.\d{1,4})?", v):
            raise ValueError("must be a number like 1 or 2.5")
    elif kind == "size":
        if v not in BOT_SIZES:
            raise ValueError("must be Off, Low, Normal or High")
    return v


# ----------------------------------------------------------------- web

SESSIONS = {}  # token -> expiry
FAILS = []      # timestamps of failed logins
SESSION_HOURS = 12
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,}$")
PASS_RE = re.compile(r"^[!-~]{6,16}$")  # printable, no spaces; bnet passwords are 16 chars max
NAME_RE = re.compile(r"^[A-Za-zÀ-ſ]{2,12}$")
GAMEACC_RE = re.compile(r"^\d+#\d+$")
MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png"}


class Handler(BaseHTTPRequestHandler):
    server_version = "ForeverPanel/1.0"

    def log_message(self, fmt, *args):
        if not self.path.startswith(("/api/status", "/api/metrics", "/api/log")):
            sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    # -- helpers
    def send_json(self, obj, code=200, extra=None):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def token(self):
        c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        return c["fp_session"].value if "fp_session" in c else ""

    def authed(self):
        exp = SESSIONS.get(self.token())
        return bool(exp and exp > time.time())

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 100_000:
            raise ValueError("request too large")
        return json.loads(self.rfile.read(n) or b"{}")

    # -- GET
    def do_GET(self):
        url = urlparse(self.path)
        p = url.path
        if p == "/" or p.startswith("/static/"):
            return self.static(p)
        if not p.startswith("/api/"):
            return self.send_error(404)
        if p == "/api/session":
            ok = self.authed()
            return self.send_json({"authed": ok, "features": features() if ok else {}})
        if not self.authed():
            return self.send_json({"error": "login required"}, 401)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            route = {
                "/api/status": self.api_status, "/api/metrics": self.api_metrics,
                "/api/players": self.api_players, "/api/accounts": self.api_accounts,
                "/api/settings": self.api_settings, "/api/log": self.api_log,
                "/api/bots": self.api_bots, "/api/updates": self.api_updates,
            }.get(p)
            if not route:
                return self.send_json({"error": "not found"}, 404)
            return self.send_json(route(q))
        except Exception as e:
            return self.send_json({"error": str(e)}, 500)

    def static(self, p):
        rel = "index.html" if p == "/" else p[len("/static/"):]
        f = (STATIC / rel).resolve()
        if STATIC.resolve() not in f.parents or not f.is_file():
            return self.send_error(404)
        data = f.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", MIME.get(f.suffix, "application/octet-stream"))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    # -- POST
    def do_POST(self):
        p = urlparse(self.path).path
        # CSRF guard: browsers cannot send this header cross-site without CORS, which we never allow.
        if self.headers.get("X-Panel") != "1":
            return self.send_json({"error": "bad request"}, 400)
        try:
            data = self.body()
        except Exception as e:
            return self.send_json({"error": str(e)}, 400)
        if p == "/api/login":
            return self.login(data)
        if p == "/api/logout":
            SESSIONS.pop(self.token(), None)
            return self.send_json({"ok": True}, extra={"Set-Cookie": "fp_session=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict"})
        if not self.authed():
            return self.send_json({"error": "login required"}, 401)
        try:
            route = {
                "/api/service": self.api_service, "/api/command": self.api_command,
                "/api/settings": self.api_settings_save, "/api/accounts": self.api_accounts_action,
                "/api/players": self.api_players_action, "/api/announce": self.api_announce,
                "/api/bots": self.api_bots_save, "/api/updates": self.api_updates_action,
            }.get(p)
            if not route:
                return self.send_json({"error": "not found"}, 404)
            return self.send_json(route(data))
        except ValueError as e:
            return self.send_json({"error": str(e)}, 400)
        except Exception as e:
            return self.send_json({"error": str(e)}, 500)

    def login(self, data):
        now = time.time()
        FAILS[:] = [t for t in FAILS if now - t < 300]
        if len(FAILS) >= 10:
            return self.send_json({"error": "Too many attempts, wait a few minutes."}, 429)
        if not CFG["password_hash"] or not check_password(str(data.get("password", "")), CFG["password_hash"]):
            FAILS.append(now)
            time.sleep(1)
            return self.send_json({"error": "Wrong password."}, 403)
        tok = secrets.token_urlsafe(32)
        SESSIONS[tok] = now + SESSION_HOURS * 3600
        return self.send_json({"ok": True}, extra={
            "Set-Cookie": f"fp_session={tok}; Max-Age={SESSION_HOURS*3600}; Path=/; HttpOnly; SameSite=Strict"})

    # -- API: read
    def api_status(self, q):
        world, bnet = unit_info(UNITS["world"]), unit_info(UNITS["bnet"])
        st = world_status() if world["active"] == "active" else None
        mtot, mused = mem_info()
        disk = os.statvfs(str(SERVER))
        return {
            "world": world, "bnet": bnet, "status": st,
            "players": LATEST.get("players"), "bots": LATEST.get("bots"),
            "wcpu": LATEST.get("wcpu"), "wmem": LATEST.get("wmem"),
            "cpu": LATEST.get("cpu"), "load": os.getloadavg(), "ncpu": os.cpu_count(),
            "mem_total": mtot, "mem_used": mused,
            "disk_total": disk.f_blocks * disk.f_frsize, "disk_free": disk.f_bavail * disk.f_frsize,
            "soap": bool(CFG["soap_pass"]),
        }

    def api_metrics(self, q):
        hours = min(max(float(q.get("hours", 1)), 0.1), 24 * CFG["keep_days"])
        since = int(time.time() - hours * 3600)
        con = db()
        rows = con.execute("SELECT t,players,bots,lag_avg,lag_peak,wcpu,wmem,cpu,mem,load1 FROM m WHERE t>=? ORDER BY t", (since,)).fetchall()
        con.close()
        step = max(1, len(rows) // 400)  # thin out to about 400 points
        cols = ["t", "players", "bots", "lag_avg", "lag_peak", "wcpu", "wmem", "cpu", "mem", "load1"]
        return {"cols": cols, "rows": rows[::step]}

    def api_players(self, q):
        rows = sql(f"""SELECT c.guid, c.name, c.level, c.race, c.class, c.zone, c.map,
                              b.email, a.username account,
                              (b.email LIKE '{BOT_EMAIL}') is_bot
                       FROM {{C}}.characters c JOIN {{A}}.account a ON a.id=c.account
                       LEFT JOIN {{A}}.battlenet_accounts b ON b.id=a.battlenet_account
                       WHERE c.online=1 ORDER BY is_bot, c.name LIMIT 2000""")
        return {"players": rows}

    def api_accounts(self, q):
        rows = sql(f"""SELECT b.id, b.email, b.joindate, b.last_login, b.locked,
                              a.id gid, a.username game_account, a.last_ip,
                              COALESCE((SELECT MAX(SecurityLevel) FROM {{A}}.account_access x WHERE x.AccountID=a.id),0) gm,
                              (SELECT COUNT(*) FROM {{C}}.characters c WHERE c.account=a.id) chars,
                              (SELECT COUNT(*) FROM {{C}}.characters c WHERE c.account=a.id AND c.online=1) online,
                              (SELECT COUNT(*) FROM {{A}}.account_banned n WHERE n.id=a.id AND n.active=1) banned
                       FROM {{A}}.battlenet_accounts b LEFT JOIN {{A}}.account a ON a.battlenet_account=b.id
                       WHERE b.email NOT LIKE '{BOT_EMAIL}' ORDER BY b.id""")
        return {"accounts": rows}

    def api_settings(self, q):
        eff, local = effective_conf(), read_local()
        out = []
        for key, label, kind, group, live in SETTINGS:
            val, src = eff.get(key, ("0" if kind == "bool" else "", "default"))
            out.append({"key": key, "label": label, "kind": kind, "group": group, "live": live,
                        "value": val, "source": src, "mine": key in local})
        size = eff.get("Bots.Size", ("", "default"))
        out.append({"key": "Bots.Size", "label": "World bot population", "kind": "size", "group": "Bots",
                    "live": True, "value": size[0], "source": size[1], "mine": "Bots.Size" in local})
        return {"settings": out}

    def api_log(self, q):
        name = q.get("file", "Server")
        if name not in ("Server", "Playerbot", "GM", "DBErrors", "Bnet", "Update"):
            raise ValueError("unknown log")
        f = UPDATE_LOG if name == "Update" else log_dir() / f"{name}.log"
        if not f.exists():
            return {"text": "", "pos": 0}
        size = f.stat().st_size
        pos = int(q.get("pos", -1))
        if pos < 0 or pos > size:
            pos = max(0, size - 30_000)  # first load / log rotated: last 30 KB
        with f.open("rb") as fh:
            fh.seek(pos)
            data = fh.read(min(size - pos, 200_000))
        return {"text": data.decode("utf-8", "replace"), "pos": pos + len(data)}

    def api_bots(self, q):
        ok, pop = soap(".bot population")
        return {"population": pop if ok else None, "error": None if ok else pop,
                "players": LATEST.get("players"), "bots": LATEST.get("bots")}

    def api_updates(self, q):
        prev = read_json(UPDATE_PREV)
        return {
            "check": read_json(UPDATE_CHECK), "job": job_state(),
            "can_rollback": bool(prev) and (SERVER / "bin/worldserver.prev").exists(), "prev": prev,
            "next_check": NEXT_CHECK["t"] if CFG.get("update_auto_check") else None,
            "backup_dir": str(BACKUPS),
            "config": {k: CFG.get(k) for k in ("update_auto_check", "update_check_weekday", "update_check_hour",
                                               "update_auto_install", "update_install_delay", "upstream_branch")},
            "now": int(time.time()),
        }

    # -- API: actions
    def api_service(self, d):
        unit, action = UNITS.get(d.get("unit")), d.get("action")
        if not unit or action not in ("start", "stop", "restart"):
            raise ValueError("bad service action")
        delay = int(d.get("delay") or 0)
        if unit == UNITS["world"] and action in ("restart", "stop") and delay > 0:
            if delay > 3600:
                raise ValueError("delay too long")
            # server restart/shutdown with an in-game countdown. "restart" exits with code 2,
            # which systemd (Restart=on-failure) restarts; "shutdown" exits 0 and stays down.
            ok, out = soap(f"server {'restart' if action == 'restart' else 'shutdown'} {delay}")
            return {"ok": ok, "output": out}
        r = subprocess.run(["systemctl", "--no-ask-password", action, unit], capture_output=True, text=True, timeout=180)
        return {"ok": r.returncode == 0, "output": (r.stdout + r.stderr).strip() or f"{action} {unit}: done"}

    def api_command(self, d):
        cmd = str(d.get("command", "")).strip().lstrip(".")
        if not cmd or len(cmd) > 500 or "\n" in cmd:
            raise ValueError("bad command")
        ok, out = soap(cmd)
        return {"ok": ok, "output": out}

    def api_announce(self, d):
        msg = " ".join(str(d.get("message", "")).split())
        if not msg or len(msg) > 250:
            raise ValueError("message must be 1-250 characters")
        kind = "notify" if d.get("kind") == "notify" else "announce"
        ok, out = soap(f"{kind} {msg}")
        return {"ok": ok, "output": out}

    def api_settings_save(self, d):
        changes = d.get("changes") or {}
        local = read_local()
        clean = {}
        for key, value in changes.items():
            if key == "Bots.Size":
                clean[key] = validate("size", value)
            elif key in SETTING_KEYS:
                try:
                    clean[key] = validate(SETTING_KEYS[key][2], value)
                except ValueError as e:
                    raise ValueError(f"{SETTING_KEYS[key][1]}: {e}")
            else:
                raise ValueError(f"unknown setting {key}")
        for key in d.get("reset") or []:
            if key in SETTING_KEYS or key == "Bots.Size":
                local.pop(key, None)
        local.update(clean)
        write_local(local)
        notes = []
        ok, out = soap("reload config")
        notes.append(("Reloaded: " if ok else "Reload failed: ") + out)
        if "Bots.Size" in clean:
            word = {"Normal": "medium"}.get(clean["Bots.Size"], clean["Bots.Size"].lower())
            ok2, out2 = soap(f"bot population {word}")
            notes.append(out2)
        restart = [SETTING_KEYS[k][1] for k in clean if k in SETTING_KEYS and not SETTING_KEYS[k][4]]
        if restart:
            notes.append("Needs a worldserver restart: " + ", ".join(restart))
        return {"ok": True, "notes": notes, "restart": bool(restart)}

    def api_accounts_action(self, d):
        action = d.get("action")
        if action == "create":
            email, pw = str(d.get("email", "")).strip(), str(d.get("password", ""))
            if not EMAIL_RE.match(email):
                raise ValueError("enter a valid email-style login")
            if not PASS_RE.match(pw):
                raise ValueError("password: 6-16 characters, no spaces")
            ok, out = soap(f"bnetaccount create {email} {pw}")
            gm = int(d.get("gm") or 0)
            if ok and gm:
                ok2, out2 = self._set_gm_for_email(email, gm)
                out += "\n" + out2
            return {"ok": ok, "output": out}
        if action == "password":
            email, pw = str(d.get("email", "")).strip(), str(d.get("password", ""))
            if not EMAIL_RE.match(email) or not PASS_RE.match(pw):
                raise ValueError("password: 6-16 characters, no spaces")
            ok, out = soap(f"bnetaccount set password {email} {pw} {pw}")
            return {"ok": ok, "output": out}
        if action == "gm":
            return dict(zip(("ok", "output"), self._set_gm_for_email(str(d.get("email", "")).strip(), int(d.get("level", 0)))))
        if action in ("ban", "unban"):
            email = str(d.get("email", "")).strip()
            if not EMAIL_RE.match(email):
                raise ValueError("bad account")
            if action == "ban":
                dur = str(d.get("duration", "-1")).strip()
                if not re.fullmatch(r"-1|\d{1,4}[smhdw]", dur):
                    raise ValueError("duration like 1d, 12h or -1 (forever)")
                reason = " ".join(str(d.get("reason") or "banned from panel").split())[:100]
                return self._for_game_accounts(email, lambda acc: f"ban account {acc} {dur} {reason}")
            return self._for_game_accounts(email, lambda acc: f"unban account {acc}")
        raise ValueError("unknown action")

    def _for_game_accounts(self, email, make_cmd):
        """Run a command for every game account (like 53#1) under a Battle.net login."""
        if not EMAIL_RE.match(email):
            raise ValueError("bad account")
        rows = sql(f"""SELECT a.username FROM {{A}}.account a JOIN {{A}}.battlenet_accounts b ON b.id=a.battlenet_account
                       WHERE b.email={sql_str(email.upper())}""")
        names = [r["username"] for r in rows if GAMEACC_RE.match(r["username"])]
        if not names:
            return {"ok": False, "output": "No game account found for that login."}
        outs, ok = [], True
        for acc in names:
            o, out = soap(make_cmd(acc))
            ok &= o
            outs.append(out)
        return {"ok": ok, "output": "\n".join(outs)}

    def _set_gm_for_email(self, email, level):
        if level not in (0, 1, 2, 3):
            raise ValueError("bad level")
        r = self._for_game_accounts(email, lambda acc: f"account set gmlevel {acc} {level} -1")
        return r["ok"], r["output"]

    def api_players_action(self, d):
        name, action = str(d.get("name", "")), d.get("action")
        if not NAME_RE.match(name):
            raise ValueError("bad character name")
        cmds = {"kick": f"kick {name}", "revive": f"revive {name}",
                "recall": f"tele name {name} $home"}
        if action == "level":
            lvl = int(d.get("level", 0))
            if not 1 <= lvl <= 80:
                raise ValueError("level 1-80")
            cmd = f"character level {name} {lvl}"
        elif action == "mute":
            mins = int(d.get("minutes", 10))
            cmd = f"mute {name} {max(1, min(mins, 10080))} muted from panel"
        elif action in cmds:
            cmd = cmds[action]
        else:
            raise ValueError("unknown action")
        ok, out = soap(cmd)
        return {"ok": ok, "output": out}

    def api_bots_save(self, d):
        size = validate("size", d.get("size", ""))
        word = {"Normal": "medium"}.get(size, size.lower())
        ok, out = soap(f"bot population {word}")
        if d.get("persist"):
            local = read_local()
            local["Bots.Size"] = size
            write_local(local)
            out += "\nSaved as the default for future starts (Bots.Size)."
        return {"ok": ok, "output": out}

    def api_updates_action(self, d):
        action = d.get("action")
        if action == "check":
            if job_state().get("running"):
                raise ValueError("an update is running")
            res = check_updates()
            if res.get("error"):
                return {"ok": False, "output": "Check failed: " + res["error"]}
            if res.get("up_to_date"):
                return {"ok": True, "output": "You are up to date."}
            return {"ok": True, "output": f"{res.get('commit_count', 0)} upstream update(s) available."}
        if action in ("install", "rollback"):
            delay = int(d.get("delay", 60))
            if not 0 <= delay <= 3600:
                raise ValueError("countdown must be 0-3600 seconds")
            start_update_job(action, delay)
            return {"ok": True, "output": f"{action.capitalize()} started. Progress shows below."}
        if action == "config":
            cfg = load_config()
            for k, typ, lo, hi in (("update_auto_check", bool, 0, 1), ("update_auto_install", bool, 0, 1),
                                   ("update_check_weekday", int, 0, 6), ("update_check_hour", int, 0, 23),
                                   ("update_install_delay", int, 0, 3600)):
                if k in d:
                    v = typ(d[k])
                    if typ is int and not lo <= v <= hi:
                        raise ValueError(f"{k} must be {lo}-{hi}")
                    cfg[k] = v
                    CFG[k] = v
            save_config(cfg)
            NEXT_CHECK["t"] = next_auto_check()
            return {"ok": True, "output": "Update schedule saved."}
        raise ValueError("unknown update action")


# ----------------------------------------------------------------- command line (used by install.sh and update.sh)

def set_password(from_stdin=False):
    if from_stdin:
        pw = sys.stdin.readline().rstrip("\n")
    else:
        pw = getpass.getpass("New panel password: ")
    if len(pw) < 8:
        sys.exit("Use at least 8 characters.")
    if not from_stdin and pw != getpass.getpass("Again: "):
        sys.exit("They don't match.")
    cfg = load_config()
    cfg["password_hash"] = hash_password(pw)
    save_config(cfg)
    print("Password saved.")


def configure():
    """Merge a JSON object from stdin into panel.json."""
    new = json.load(sys.stdin)
    unknown = set(new) - set(DEFAULTS)
    if unknown:
        sys.exit("unknown settings: " + ", ".join(sorted(unknown)))
    cfg = load_config()
    cfg.update(new)
    save_config(cfg)


def create_soap_account():
    """Create the panel's own game account (or give it a new password) straight in the auth database.

    Same SRP6 registration as the server's `account create`. Doing it here means the password never
    shows up in the server console or its log.
    """
    user = CFG["soap_user"].upper()
    if not re.fullmatch(r"[A-Z0-9]{3,16}", user):
        sys.exit("soap_user must be 3-16 letters or digits")
    pw = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(16))
    salt = secrets.token_bytes(32)
    n = int("894B645E89E1535BBDAD5B8B290650530801B18EBFBF5E8FAB3C82872A3E9BB7", 16)
    inner = hashlib.sha1(f"{user}:{pw}".encode()).digest()
    x = int.from_bytes(hashlib.sha1(salt + inner).digest(), "little")
    verifier = pow(7, x, n).to_bytes(32, "little")
    auth = db_info("auth")
    mysql(auth, auth["name"], stdin=f"""
        START TRANSACTION;
        UPDATE account SET salt=0x{salt.hex()}, verifier=0x{verifier.hex()} WHERE username='{user}';
        INSERT INTO account (username, salt, verifier, reg_mail, email, joindate)
            SELECT '{user}', 0x{salt.hex()}, 0x{verifier.hex()}, '', '', NOW() FROM DUAL
            WHERE NOT EXISTS (SELECT 1 FROM account WHERE username='{user}');
        REPLACE INTO account_access (AccountID, SecurityLevel, RealmID)
            SELECT id, 3, -1 FROM account WHERE username='{user}';
        COMMIT;""")
    cfg = load_config()
    cfg["soap_pass"] = pw
    save_config(cfg)
    print(f"Account {user} is ready.")


def dump_database(kind):
    """mysqldump one of the four databases to stdout."""
    info = db_info(kind)
    r = subprocess.run(["mysqldump", *info["args"], "--single-transaction", "--quick", "--routines",
                        "--no-tablespaces", info["name"]], env=dict(os.environ, MYSQL_PWD=info["password"]))
    sys.exit(r.returncode)


def shell_env():
    """Settings for update.sh as shell assignments."""
    vals = {"SRC": CFG["source_dir"], "BUILD": CFG["build_dir"], "SRV": CFG["server_dir"], "DATA": DATA,
            "BACKUPS": BACKUPS, "WORLD": UNITS["world"], "BNET": UNITS["bnet"],
            "UPSTREAM_REMOTE": CFG["upstream_remote"], "UPSTREAM_BRANCH": CFG["upstream_branch"],
            "JOBS": int(CFG["build_jobs"]), "KEEP_BACKUPS": max(1, int(CFG["keep_backups"]))}
    for k, v in vals.items():
        print(f"{k}={shlex.quote(str(v))}")


def doctor():
    """Check every part and say how to fix what is wrong. Exit code 1 if anything failed."""
    bad = 0

    def check(name, fn, fix):
        nonlocal bad
        try:
            res = fn()
            good, note = res if isinstance(res, tuple) else (bool(res), "")
        except Exception as e:
            good, note = False, str(e).splitlines()[0] if str(e) else type(e).__name__
        print(f"  [{' ok ' if good else 'FAIL'}] {name}" + (f": {note}" if note else ""))
        if not good:
            bad += 1
            print(f"         fix: {fix}")

    def unit_ok(u):
        i = unit_info(u)
        return i["active"] == "active", i["active"]

    def may_control():
        if os.getuid() == 0:
            return True, "running as root"
        for u in UNITS.values():
            if unit_info(u)["active"] != "active":
                return False, f"{u} is not running, so this can't be tested"
            # starting a unit that already runs does nothing, but still needs the permission
            r = subprocess.run(["systemctl", "--no-ask-password", "start", u], capture_output=True, text=True, timeout=30)
            if r.returncode != 0:
                return False, r.stderr.strip()
        return True, ""

    def web():
        con = http.client.HTTPConnection(CFG["bind_ip"], int(CFG["port"]), timeout=5)
        con.request("GET", "/api/session")
        return con.getresponse().status == 200, f"http://{CFG['bind_ip']}:{CFG['port']}/"

    def soap_ok():
        ok, out = soap("server info", timeout=10)
        return ok, "" if ok else out

    def status_ok():
        st = world_status()
        return bool(st and st.get("status") == "up"), (st or {}).get("status", "no answer")

    print("Forever Panel check")
    check("server folder", lambda: (CONF_MAIN.is_file(), str(SERVER)), "run install.sh again with --server-dir")
    check("database login", lambda: bool(sql("SELECT COUNT(*) n FROM {A}.account")),
          "check that MySQL runs and LoginDatabaseInfo in worldserver.conf is right")
    check("world server", lambda: unit_ok(UNITS["world"]), f"sudo systemctl start {UNITS['world']}")
    check("login server", lambda: unit_ok(UNITS["bnet"]), f"sudo systemctl start {UNITS['bnet']}")
    check("status endpoint", status_ok, f"restart the world server so it reads {CONF_DIR}/zz-8-panel.conf")
    check("commands (SOAP)", soap_ok, "sudo forever-panel fix-account, and restart the world server if it still fails")
    check("may start/stop the servers", may_control, "run install.sh again")
    check("panel password", lambda: bool(CFG["password_hash"]), "sudo forever-panel set-password")
    check("web page", web, "sudo systemctl restart forever-panel; then: journalctl -u forever-panel -n 30")
    if features()["updates"]:
        check("updates: source code", lambda: (True, installed_commit()[:10]) if git("rev-parse", "HEAD").returncode == 0 else False,
              "check source_dir in panel.json")
    else:
        print("  [ -- ] updates: off (no source code folder set)")
    print("\nEverything works." if not bad else f"\n{bad} problem(s) found.")
    sys.exit(1 if bad else 0)


USAGE = """usage: panel.py [option]     (no option: run the web panel)
  --set-password [--stdin]   set the login password
  --doctor                   check every part and say how to fix problems
  --command "CMD"            run one server console command
used by install.sh and update.sh:
  --configure (JSON on stdin), --create-soap-account, --is-up, --dump DB, --realm-build, --shell-env"""


def main():
    args = sys.argv[1:]
    opt = args[0] if args else ""
    if opt == "--set-password":
        return set_password("--stdin" in args)
    if opt == "--configure":
        return configure()
    if opt == "--create-soap-account":
        return create_soap_account()
    if opt == "--doctor":
        return doctor()
    if opt == "--command" and len(args) == 2:
        ok, out = soap(args[1])
        print(out)
        sys.exit(0 if ok else 1)
    if opt == "--is-up":
        sys.exit(0 if (world_status() or {}).get("status") == "up" else 1)
    if opt == "--dump" and len(args) == 2 and args[1] in DB_KEYS:
        return dump_database(args[1])
    if opt == "--realm-build":
        return print(sql("SELECT gamebuild FROM {A}.realmlist LIMIT 1")[0]["gamebuild"])
    if opt == "--shell-env":
        return shell_env()
    if opt:
        sys.exit(USAGE)
    if not CFG["password_hash"]:
        sys.exit("No password set. Run: sudo forever-panel set-password")
    threading.Thread(target=sampler, daemon=True).start()
    if features()["updates"]:
        threading.Thread(target=updater, daemon=True).start()
    httpd = ThreadingHTTPServer((CFG["bind_ip"], int(CFG["port"])), Handler)
    print(f"Forever Panel on http://{CFG['bind_ip']}:{CFG['port']}/", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
