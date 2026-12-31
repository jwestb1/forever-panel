#!/bin/bash
# Forever Panel installer. Run:  sudo ./install.sh
# Safe to run again: it keeps your settings and repairs what is missing. See --help for options.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP=/opt/forever-panel
DATA=/var/lib/forever-panel
UNIT_DIR=/etc/systemd/system
RULE=/etc/polkit-1/rules.d/50-forever-panel.rules
MARK="# Created by Forever Panel (install.sh)"

SERVER_DIR="" BIND="" PORT="" YES=0 PW_STDIN=0 NO_SOURCE=0 SOURCE_ARG="" REPLACE=0

usage() { cat <<X
Forever Panel installer for a ForeverCore server that already works.

  sudo ./install.sh [options]

  --server-dir DIR   the server's install folder (has bin/worldserver and etc/worldserver.conf)
  --source-dir DIR   the ForeverCore source checkout, for the Updates tab
  --no-updates       leave the Updates tab off
  --bind ADDRESS     address the web page listens on (asked if not given)
  --port PORT        web page port (default 8090)
  --yes              don't ask, use the defaults (restarts the game server if needed)
  --password-stdin   read the panel password from standard input
  --replace          replace a Forever Panel that was set up another way
X
}
while [[ $# -gt 0 ]]; do
    case "$1" in
        --server-dir) SERVER_DIR="${2:?}"; shift ;;
        --source-dir) SOURCE_ARG="${2:?}"; shift ;;
        --no-updates) NO_SOURCE=1 ;;
        --bind) BIND="${2:?}"; shift ;;
        --port) PORT="${2:?}"; shift ;;
        --yes|-y) YES=1 ;;
        --password-stdin) PW_STDIN=1 ;;
        --replace) REPLACE=1 ;;
        -h|--help) usage; exit 0 ;;
        *) usage; exit 2 ;;
    esac
    shift
done

if [[ -t 1 ]]; then B=$'\e[1m' G=$'\e[32m' Y=$'\e[33m' R=$'\e[31m' N=$'\e[0m'; else B="" G="" Y="" R="" N=""; fi
step() { echo; echo "${B}==> $*${N}"; }
ok()   { echo "  ${G}ok${N}  $*"; }
warn() { echo "  ${Y}!${N}   $*"; }
die()  { echo; echo "${R}Stopped:${N} $*" >&2; exit 1; }
ask()  { # ask <question> <default>: prints the answer
    local a=""
    if (( YES )) || ! { : </dev/tty; } 2>/dev/null; then echo "$2"; return; fi
    read -r -p "  $1 [$2]: " a </dev/tty; echo "${a:-$2}"
}
yes_no() { # yes_no <question>: default yes
    local a; a=$(ask "$1 (y/n)" y); [[ "$a" =~ ^[Yy] ]]
}
trap 'echo; echo "${R}The installer stopped on line $LINENO.${N} Fix the message above and run it again; it picks up where it left off." >&2' ERR

[[ $EUID -eq 0 ]] || die "run it with sudo:  sudo ./install.sh"
[[ -f "$REPO/panel/panel.py" ]] || die "run this from the forever-panel folder you downloaded"
[[ -d /run/systemd/system ]] || die "this needs a Linux with systemd (Ubuntu 24.04 or newer)"

# ----------------------------------------------------------------- 1. what is here
step "Looking for your ForeverCore server"

is_server() { [[ -x "$1/bin/worldserver" && -f "$1/etc/worldserver.conf" ]]; }

find_servers() {
    local p f
    # a running worldserver, then systemd services, then the usual folders
    for p in $(pgrep -x worldserver || true); do f=$(readlink "/proc/$p/exe" || true); [[ -n "$f" ]] && dirname "$(dirname "${f% (deleted)}")"; done
    grep -hsoE '/[^ "]*/bin/worldserver' "$UNIT_DIR"/*.service | sed 's|/bin/worldserver$||' || true
    find /home /root /opt /srv /usr/local -maxdepth 6 -path '*/etc/worldserver.conf' -printf '%h\n' 2>/dev/null | sed 's|/etc$||' || true
}
if [[ -z "$SERVER_DIR" && -f "$DATA/panel.json" ]]; then
    SERVER_DIR=$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1])).get("server_dir",""))' "$DATA/panel.json")
fi
if [[ -z "$SERVER_DIR" ]]; then
    mapfile -t found < <(find_servers | awk '!seen[$0]++' | while read -r d; do if is_server "$d"; then echo "$d"; fi; done)
    if (( ${#found[@]} > 1 )); then echo "  Found more than one server:"; printf '    %s\n' "${found[@]}"; fi
    SERVER_DIR=$(ask "Server folder" "${found[0]:-/path/to/server}")
fi
SERVER_DIR=$(realpath -m "$SERVER_DIR")
is_server "$SERVER_DIR" || die "no ForeverCore server in $SERVER_DIR (needs bin/worldserver and etc/worldserver.conf).
  Forever Panel manages a server that already works; it does not install the game server.
  Set that up first (https://github.com/Karrz1/ForeverCore), or pass --server-dir."
ok "server: $SERVER_DIR"

unit_for() { # the systemd unit that runs <server>/bin/<program>
    grep -lsE "^ExecStart=.*$SERVER_DIR/bin/$1( |\"|\$)" "$UNIT_DIR"/*.service | head -1 | xargs -r basename || true
}
WORLD_UNIT=$(unit_for worldserver); BNET_UNIT=$(unit_for bnetserver)

RUN_USER=""
if [[ -n "$WORLD_UNIT" ]]; then RUN_USER=$(systemctl show -p User --value "$WORLD_UNIT"); RUN_USER=${RUN_USER:-root}; fi
if [[ -z "$RUN_USER" ]]; then
    for p in $(pgrep -x worldserver || true); do
        if [[ "$(readlink "/proc/$p/exe" || true)" == "$SERVER_DIR/bin/worldserver"* ]]; then RUN_USER=$(ps -o user:64= -p "$p" | tr -d ' '); fi
    done
fi
RUN_USER=${RUN_USER:-$(stat -c %U "$SERVER_DIR/bin/worldserver")}
id "$RUN_USER" >/dev/null 2>&1 || die "the server belongs to an unknown user ($RUN_USER)"
RUN_GROUP=$(id -gn "$RUN_USER")
ok "runs as: $RUN_USER"
[[ "$RUN_USER" == root ]] && warn "the server runs as root, so the panel will too. A normal user is safer."
as_user() { if [[ "$RUN_USER" == root ]]; then "$@"; else runuser -u "$RUN_USER" -- "$@"; fi; }
panel()   { as_user env FOREVER_PANEL_DATA="$DATA" python3 -I "$APP/panel.py" "$@"; }

old_panel=$(systemctl show -p WorkingDirectory --value forever-panel.service 2>/dev/null || true)
if [[ -f "$UNIT_DIR/forever-panel.service" && "$old_panel" != "$APP" && $REPLACE -eq 0 ]]; then
    die "there is already a Forever Panel in $old_panel, set up another way.
  Run again with --replace to switch to this one. The old folder stays; its password and graphs are not copied."
fi

# ----------------------------------------------------------------- 2. packages
step "Checking the programs it needs"
missing=()
need() { command -v "$1" >/dev/null || missing+=("$2"); }
need python3 python3; need mysql mysql-client; need mysqldump mysql-client; need pkaction polkitd; need pgrep procps
[[ -n "$WORLD_UNIT" && -n "$BNET_UNIT" ]] || need screen screen
if (( ${#missing[@]} )); then
    mapfile -t missing < <(printf '%s\n' "${missing[@]}" | sort -u)
    command -v apt-get >/dev/null || die "please install: ${missing[*]}"
    yes_no "Install these packages: ${missing[*]}?" || die "they are needed: ${missing[*]}"
    apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${missing[@]}" >/dev/null
fi
python3 -I -c 'import sys; sys.exit(sys.version_info < (3, 9))' || die "Python 3.9 or newer is needed"
if [[ "$RUN_USER" != root ]]; then
    polkit_version=$(pkaction --version | grep -oE '[0-9.]+' | head -1)
    dpkg --compare-versions "$polkit_version" ge 0.106 2>/dev/null \
        || die "polkit $polkit_version is too old (0.106 or newer needed). Ubuntu 24.04 and newer have it."
fi
ok "everything is installed"

# ----------------------------------------------------------------- 3. source code, for the Updates tab
SRC="" BUILD="" REMOTE="origin" BRANCH=""
if (( ! NO_SOURCE )); then
    step "Looking for the ForeverCore source code (for the Updates tab)"
    roots=("$(dirname "$SERVER_DIR")" "$(getent passwd "$RUN_USER" | cut -d: -f6)" /opt /srv /usr/src)
    [[ -n "$SOURCE_ARG" ]] && roots=("$SOURCE_ARG")
    while read -r cache; do
        if grep -qxF "CMAKE_INSTALL_PREFIX:PATH=$SERVER_DIR" "$cache"; then
            BUILD=$(dirname "$cache"); SRC=$(sed -n 's/^CMAKE_HOME_DIRECTORY:INTERNAL=//p' "$cache"); break
        fi
    done < <(find "${roots[@]}" -maxdepth 5 -name CMakeCache.txt 2>/dev/null | awk '!seen[$0]++')
    src_git() { as_user git -C "$SRC" "$@" 2>/dev/null; }
    if [[ -n "$SRC" ]] && command -v git >/dev/null && src_git rev-parse HEAD >/dev/null; then
        up=$(src_git rev-parse --abbrev-ref '@{u}' || true)
        if [[ "$up" == */* ]]; then REMOTE=${up%%/*}; BRANCH=${up#*/}
        elif [[ -d "$SRC/src/modules/PlayerbotV2" ]]; then BRANCH=forever-bots
        else BRANCH=forever; fi
        if src_git remote get-url "$REMOTE" >/dev/null && [[ "$(stat -c %U "$SRC")" == "$RUN_USER" ]]; then
            ok "source: $SRC (updates from $REMOTE/$BRANCH)"
        else SRC=""; fi
    else SRC=""; fi
    if [[ -z "$SRC" ]]; then BUILD=""; warn "no usable git checkout that built this server; the Updates tab stays hidden"; fi
fi

# ----------------------------------------------------------------- 4. address and password
step "Web page"
if [[ -f "$DATA/panel.json" ]]; then
    old() { python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1])).get(sys.argv[2],""))' "$DATA/panel.json" "$1"; }
    BIND=${BIND:-$(old bind_ip)}; PORT=${PORT:-$(old port)}
fi
PORT=${PORT:-8090}
[[ "$PORT" =~ ^[0-9]+$ ]] && (( PORT > 1023 && PORT < 65536 )) || die "--port must be between 1024 and 65535"
if [[ -z "$BIND" ]]; then
    opts=() names=()
    ts=$(command -v tailscale >/dev/null && tailscale ip -4 2>/dev/null | head -1 || true)
    [[ -n "$ts" ]] && { opts+=("$ts"); names+=("your Tailscale devices only (recommended)"); }
    opts+=(127.0.0.1); names+=("this machine only")
    while read -r ip; do
        [[ "$ip" == "$ts" ]] || { opts+=("$ip"); names+=("everyone on that network"); }
    done < <(ip -4 -o addr show scope global 2>/dev/null | awk '$2 !~ /^(docker|br-|veth|virbr|lxd|tailscale)/ {sub("/.*","",$4); print $4}')
    echo "  Who should be able to open the panel?"
    for i in "${!opts[@]}"; do printf '    %d) %-16s %s\n' $((i + 1)) "${opts[$i]}" "${names[$i]}"; done
    n=$(ask "Number" 1)
    [[ "$n" =~ ^[0-9]+$ ]] && (( n >= 1 && n <= ${#opts[@]} )) || die "pick a number from the list"
    BIND=${opts[$((n - 1))]}
fi
[[ "$BIND" == 0.0.0.0 ]] && warn "0.0.0.0 means every network this machine is on. Never forward this port from the internet."
ok "address: http://$BIND:$PORT/"

# ----------------------------------------------------------------- 5. files
step "Installing the panel"
pgrep -f "$APP/update.sh" >/dev/null && die "a server update is running in the panel. Wait until it is finished, then run this again."
systemctl stop forever-panel.service 2>/dev/null || true
install -d -m 755 "$APP" "$APP/static"
install -m 644 "$REPO/panel/panel.py" "$APP/panel.py"
install -m 755 "$REPO/panel/update.sh" "$APP/update.sh"
install -m 644 "$REPO"/panel/static/* "$APP/static/"
install -d -m 700 -o "$RUN_USER" -g "$RUN_GROUP" "$DATA"
ok "program in $APP, data in $DATA"

if [[ -z "$WORLD_UNIT" ]]; then WORLD_UNIT=forever-world.service; NEW_WORLD=1; else NEW_WORLD=0; fi
if [[ -z "$BNET_UNIT" ]]; then BNET_UNIT=forever-bnet.service; NEW_BNET=1; else NEW_BNET=0; fi
S_DIR="$SERVER_DIR" W="$WORLD_UNIT" L="$BNET_UNIT" A="$BIND" PO="$PORT" SR="$SRC" BU="$BUILD" RE="$REMOTE" BR="$BRANCH" python3 -I -c '
import json, os
e = os.environ
c = dict(server_dir=e["S_DIR"], world_unit=e["W"], bnet_unit=e["L"], bind_ip=e["A"], port=int(e["PO"]), source_dir=e["SR"], build_dir=e["BU"])
if e["SR"]: c.update(upstream_remote=e["RE"], upstream_branch=e["BR"])
print(json.dumps(c))' | panel --configure

panel --dump auth >/dev/null 2>&1 || die "can't open the auth database with the login in $SERVER_DIR/etc/worldserver.conf.
  Is MySQL running? Has the server been started at least once?"
ok "database login works"

# ----------------------------------------------------------------- 6. services
mk_unit() { # mk_unit <unit> <program> <description> <extra lines>
    cat > "$UNIT_DIR/$1" <<X
$MARK
[Unit]
Description=$3 (console: screen -r ${1%.service})
After=network-online.target mysql.service
Wants=network-online.target

[Service]
Type=simple
User=$RUN_USER
WorkingDirectory=$SERVER_DIR/bin
ExecStart=$(command -v screen) -DmS ${1%.service} $SERVER_DIR/bin/$2 -c $SERVER_DIR/etc/$2.conf
$4
Restart=on-failure
RestartSec=15

[Install]
WantedBy=multi-user.target
X
}
RUN_UID=$(id -u "$RUN_USER")
if (( NEW_WORLD || NEW_BNET )); then
    step "Setting up background services for the game"
    (( NEW_WORLD )) && mk_unit "$WORLD_UNIT" worldserver "WoW Forever world server" \
"ExecStop=$(command -v screen) -S ${WORLD_UNIT%.service} -X stuff \"server shutdown 1\\n\"
ExecStop=/bin/sh -c \"while pgrep -u $RUN_UID -x worldserver >/dev/null; do sleep 1; done\"
TimeoutStopSec=120"
    (( NEW_BNET )) && mk_unit "$BNET_UNIT" bnetserver "WoW Forever login server" ""
    systemctl daemon-reload
    systemctl enable --quiet "$WORLD_UNIT" "$BNET_UNIT"
    ok "$WORLD_UNIT and $BNET_UNIT start by themselves after a reboot or crash"
else
    ok "uses your services $WORLD_UNIT and $BNET_UNIT"
fi

if [[ "$RUN_USER" != root ]]; then
    mkdir -p "$(dirname "$RULE")"
    cat > "$RULE" <<X
// Forever Panel: let $RUN_USER start, stop and restart these two services, nothing else.
polkit.addRule(function(action, subject) {
    if (action.id == "org.freedesktop.systemd1.manage-units" && subject.user == "$RUN_USER") {
        var unit = action.lookup("unit"), verb = action.lookup("verb");
        if ((unit == "$WORLD_UNIT" || unit == "$BNET_UNIT") && (verb == "start" || verb == "stop" || verb == "restart"))
            return polkit.Result.YES;
    }
});
X
    chmod 644 "$RULE"
fi

cat > "$UNIT_DIR/forever-panel.service" <<X
$MARK
[Unit]
Description=Forever Panel (web panel for the WoW Forever server)
After=network-online.target mysql.service tailscaled.service
Wants=network-online.target

[Service]
Type=simple
User=$RUN_USER
WorkingDirectory=$APP
Environment=FOREVER_PANEL_DATA=$DATA
ExecStart=/usr/bin/python3 -I $APP/panel.py
Restart=always
RestartSec=5
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
X

cat > /usr/local/bin/forever-panel <<X
#!/bin/bash
# Forever Panel command line. Created by install.sh.
[[ \$EUID -eq 0 ]] || exec sudo "\$0" "\$@"
panel() { runuser -u "$RUN_USER" -- env FOREVER_PANEL_DATA="$DATA" python3 -I "$APP/panel.py" "\$@"; }
case "\${1:-}" in
    doctor) panel --doctor ;;
    set-password) shift; panel --set-password "\$@" && systemctl restart forever-panel ;;
    command) panel --command "\${2:?usage: forever-panel command \"server info\"}" ;;
    fix-account) panel --create-soap-account && systemctl restart forever-panel ;;
    restart) systemctl restart forever-panel ;;
    logs) journalctl -u forever-panel -n 100 --no-pager ;;
    *) echo "usage: forever-panel doctor | set-password | command \"CMD\" | fix-account | restart | logs" ;;
esac
X
chmod 755 /usr/local/bin/forever-panel
systemctl daemon-reload

# ----------------------------------------------------------------- 7. connect to the world server
step "Connecting to the world server"
CONF_D="$SERVER_DIR/etc/worldserver.conf.d"
CONF="$CONF_D/zz-8-panel.conf"
[[ -d "$CONF_D" ]] || install -d -o "$RUN_USER" -g "$RUN_GROUP" "$CONF_D"
RESTART=0
if [[ ! -f "$CONF" ]] || ! panel --is-up; then
    if [[ -f "$CONF" ]]; then cp -p "$CONF" "$CONF.bak"; fi
    TOKEN=$(python3 -I -c 'import secrets; print(secrets.token_hex(24))')
    (umask 077; cat > "$CONF" <<X
[worldserver]
# Forever Panel: console commands (SOAP) and the read-only status page, both reachable from this machine only.
SOAP.Enabled = 1
SOAP.IP = "127.0.0.1"
SOAP.Port = 7878
StatusServer.Token = "$TOKEN"
StatusServer.BindIP = "127.0.0.1"
StatusServer.Port = 8087
X
    )
    chown "$RUN_USER:$RUN_GROUP" "$CONF"
    printf '{"status_token": "%s", "status_url": "http://127.0.0.1:8087/status", "soap_url": "http://127.0.0.1:7878/"}' "$TOKEN" | panel --configure
    RESTART=1
    ok "wrote $CONF (your own config files are not changed)"
fi
if (( RESTART )) || ! panel --command "server info" >/dev/null 2>&1; then panel --create-soap-account; fi

wait_up() { local i; for i in $(seq 1 180); do if panel --is-up; then return 0; fi; sleep 5; done; return 1; }
if (( RESTART )); then
    if yes_no "Restart the game server now to turn this on? Players are disconnected for a few minutes"; then
        # copies started by hand (not by the services) would keep the ports busy
        for prog in worldserver bnetserver; do
            unit=$WORLD_UNIT; [[ $prog == bnetserver ]] && unit=$BNET_UNIT
            if ! systemctl is-active --quiet "$unit"; then
                for p in $(pgrep -u "$RUN_UID" -x "$prog" || true); do
                    echo "  stopping the $prog you started by hand"
                    kill -TERM "$p"; for _ in $(seq 1 120); do kill -0 "$p" 2>/dev/null || break; sleep 1; done
                    kill -0 "$p" 2>/dev/null && die "$prog (process $p) does not stop; close it and run this again"
                done
            fi
        done
        echo "  restarting the world server; this can take a few minutes ..."
        systemctl restart "$WORLD_UNIT"
        wait_up || die "the world server did not come up. Look at $SERVER_DIR/logs/Server.log, then run this again."
        systemctl start "$BNET_UNIT"
        ok "the world server is up and connected"
    else
        warn "the panel can't send commands until you restart the world server:  sudo systemctl restart $WORLD_UNIT"
    fi
else
    ok "already connected"
fi

# ----------------------------------------------------------------- 8. password, start, check
step "Panel password"
if (( PW_STDIN )); then panel --set-password --stdin
elif panel --shell-env >/dev/null && python3 -I -c 'import json,sys; sys.exit(not json.load(open(sys.argv[1])).get("password_hash"))' "$DATA/panel.json"; then
    ok "keeping the password you have (change it with: sudo forever-panel set-password)"
elif { : </dev/tty; } 2>/dev/null; then
    echo "  Choose a password for the web page (at least 8 characters)."
    until panel --set-password </dev/tty; do :; done
else die "no password given; use --password-stdin"; fi

systemctl enable --quiet forever-panel.service
systemctl restart forever-panel.service
sleep 3
step "Checking"
if panel --doctor; then
    echo; echo "${G}${B}Forever Panel is ready:${N}  ${B}http://$BIND:$PORT/${N}"
else
    echo; warn "Some checks failed; the lines marked 'fix' say what to do. Check again with: sudo forever-panel doctor"
    echo "  Panel address: http://$BIND:$PORT/"
fi
if [[ "$BIND" != 127.* ]] && command -v ufw >/dev/null && ufw status | grep -q '^Status: active'; then
    echo; warn "Your firewall (ufw) is on. If the page doesn't open, allow it from your own network only, for example:"
    echo "      sudo ufw allow from 192.168.0.0/16 to any port $PORT proto tcp"
    echo "      sudo ufw allow in on tailscale0 to any port $PORT proto tcp"
fi
exit 0
