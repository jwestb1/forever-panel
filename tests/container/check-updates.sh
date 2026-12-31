#!/bin/bash
# Runs inside the test container after install.sh: web API, a real update run, interruptions, rollback.
U=http://127.0.0.1:8090; J=$(mktemp); F=0; S=/home/gamer/wow/server; D=/var/lib/forever-panel
ck() { if eval "$2" >/dev/null 2>&1; then echo "  ok   $1"; else echo "  FAIL $1"; F=1; fi; }
get() { curl -s -m 60 -b $J "$U$1"; }
post() { curl -s -m 60 -b $J -c $J -H 'X-Panel: 1' -H 'Content-Type: application/json' -d "$2" "$U$1"; }
ph() { python3 -c "import json;print(json.load(open('$D/update-state.json'))['phase'])"; }
wait_end() { local i; for i in $(seq 300); do pgrep -f "forever-panel/update.sh" >/dev/null || return 0; sleep .3; done; return 1; }
wait_ph() { local i; for i in $(seq 300); do [[ "$(ph 2>/dev/null)" == $1 ]] && return 0; sleep .3; done; return 1; }
rev() { $S/bin/worldserver --version | grep -oE '[0-9a-f]{12}'; }
OLD=$(rev)
login() { post /api/login '{"password":"test-password-1"}'; }
ck "no login, no data" 'get /api/accounts | grep -q "login required"'
ck "wrong password refused" 'post /api/login "{\"password\":\"nope\"}" | grep -q Wrong'
login >/dev/null
ck "request without the panel header refused" '[ $(curl -s -b $J -o /dev/null -w "%{http_code}" -d "{}" $U/api/service) = 400 ]'
ck "accounts" 'get /api/accounts | grep -q ADMIN@EXAMPLE.COM && ! get /api/accounts | grep -q PLAYERBOT'
ck "players" 'get /api/players | grep -q Brannock'
ck "server log" 'get "/api/log?file=Server" | grep -q initialized'
ck "status" 'get /api/status | grep -q "\"uptime_s\""'
ck "settings saved and reloaded" 'post /api/settings "{\"changes\":{\"Rate.XP.Kill\":\"3\"}}" | grep -q Reloaded && grep -q "Rate.XP.Kill = 3" $S/etc/worldserver.conf.d/zz-9-local.conf'
ck "command" 'post /api/command "{\"command\":\".server info\"}" | grep -q Online'
ck "restart login server (permission rule)" 'post /api/service "{\"unit\":\"bnet\",\"action\":\"restart\"}" | grep -q "\"ok\": true"'
ck "panel user may not control other services" '! runuser -u gamer -- systemctl --no-ask-password restart mysql'
ck "update found" 'post /api/updates "{\"action\":\"check\"}" | grep -q "2 upstream"'
# panel restarted during the compile
touch /slow; post /api/updates '{"action":"install","delay":0}' >/dev/null; wait_ph building; sleep 1; SECOND=$(post /api/updates '{"action":"install","delay":0}' | grep "already running"); systemctl restart forever-panel; rm /slow; sleep 4; login >/dev/null
ck "interrupted compile: shown as unfinished, old version runs" 'get /api/updates | grep -q "\"resume\": true" && [ $(rev) = $OLD ]'
post /api/updates '{"action":"install","delay":0}' >/dev/null; wait_end; NEW=$(rev)
ck "a second click while it runs is refused" '[ "$SECOND" ]'
ck "resumed update installed by the panel service" '[ $(ph) = done ] && [ $NEW != $OLD ] && systemctl is-active forever-world forever-bnet'
ck "local patch kept, new client build accepted" '[ -f /home/gamer/wow/ForeverCore/patch.txt ] && grep -q 71999 $S/etc/worldserver.conf && grep -q 71999 $S/etc/bnetserver.conf'
ck "databases backed up" 'zcat $D/backups/*/characters.sql.gz | grep -q Brannock'
post /api/updates '{"action":"rollback","delay":0}' >/dev/null; wait_end
ck "rollback" '[ $(rev) = $OLD ] && systemctl is-active forever-world'
# new version that can't start
touch /tmp-bad; sleep 1; post /api/updates '{"action":"install","delay":0}' >/dev/null; wait_end; rm /tmp-bad
ck "broken new version: old one is put back" '[ $(ph) = failed ] && grep -q "did not start. Putting" $D/update.log && [ $(rev) = $OLD ] && systemctl is-active forever-world forever-bnet'
# cut off with both servers down
systemctl stop forever-panel forever-world forever-bnet; echo '{"action":"install","phase":"stopping","detail":"","t":1,"pid":1,"started":1}' > $D/update-state.json; systemctl start forever-panel; sleep 3; wait_end
ck "cut off while servers were down: panel starts them" 'systemctl is-active forever-world forever-bnet'
login >/dev/null; COOKIE=$(cat $J); post /api/logout '{}' >/dev/null; echo "$COOKIE" > $J
ck "old session is dead after signing out" 'get /api/accounts | grep -q "login required"'
ck "secrets are private" '[ $(stat -c %a $D/panel.json) = 600 ] && [ $(stat -c %a $D) = 700 ]'
[ $F = 0 ] && echo "all passed" || { echo "SOME FAILED"; tail -40 $D/update.log; }
