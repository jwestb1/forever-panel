#!/bin/bash
# Runs inside a fresh test container: hand-started server, typed answers, running it twice, uninstall.
F=0; S=/home/gamer/wow/server; D=/var/lib/forever-panel; cd /repo
ck() { if eval "$2" >/dev/null 2>&1; then echo "  ok   $1"; else echo "  FAIL $1"; F=1; fi; }
grep -v '^LoginDatabaseInfo' $S/etc/worldserver.conf > /x; before=$(md5sum < $S/etc/worldserver.conf)
runuser -u gamer -- bash -c "cd $S/bin; for b in worldserver bnetserver; do (sleep 9999 | setsid ./\$b -c ../etc/\$b.conf >/dev/null 2>&1 &) ; done"; sleep 2; hand=$(pgrep -x worldserver)
# real terminal prompts: server folder, packages, address, restart, password twice (first pair differs)
(sleep 2; printf '\n'; sleep 1; printf 'y\n'; sleep 14; printf '1\n'; sleep 3; printf 'y\n'; sleep 25; printf 'password-A\n'; sleep 1; printf 'password-B\n'; sleep 1; printf 'password-A\n'; sleep 1; printf 'password-A\n'; sleep 9) | script -qec "bash ./install.sh" /dev/null > /inst.log 2>&1
ck "typed install finishes" 'grep -q "Everything works" /inst.log'
ck "hand-started server replaced by the service" '[ -n "$hand" ] && ! kill -0 $hand && systemctl is-active forever-world'
ck "own config untouched" '[ "$(md5sum < $S/etc/worldserver.conf)" = "$before" ]'
ck "listens only where asked" 'ss -ltn | grep -q "127.0.0.1:8090" && ! ss -ltn | grep -q "0.0.0.0:8090"'
ck "password not on screen" '! grep -q "password-A" /inst.log'
w=$(pgrep -x worldserver); c=$(md5sum < $D/panel.json)
timeout 60 bash ./install.sh --yes > /inst2.log 2>&1
ck "second run: works, no game restart, settings kept" 'grep -q "Everything works" /inst2.log && [ "$(pgrep -x worldserver)" = "$w" ] && [ "$(md5sum < $D/panel.json)" = "$c" ]'
ck "helper command" 'forever-panel command "server info" | grep -q Online && forever-panel doctor'
ck "wrong server folder explained" '! bash ./install.sh --yes --server-dir /nope > /bad.log 2>&1; grep -q "does not install the game server" /bad.log'
systemctl stop forever-world; ck "doctor reports a stopped server with a fix" '! forever-panel doctor > /doc.log; grep -q "fix: sudo systemctl start forever-world" /doc.log'; systemctl start forever-world
bash ./uninstall.sh --yes > /un.log 2>&1
ck "uninstall: panel gone, game services stay" '[ ! -e /opt/forever-panel ] && [ ! -e /usr/local/bin/forever-panel ] && ! systemctl cat forever-panel && systemctl is-active forever-world && [ -d $D ]'
timeout 90 bash ./install.sh --yes --no-updates > /inst3.log 2>&1
ck "install again after uninstall, without updates" 'grep -q "Everything works" /inst3.log && grep -q "updates: off" /inst3.log'
bash ./uninstall.sh --yes --purge >/dev/null 2>&1; ck "purge removes the data" '[ ! -e $D ]'
[ $F = 0 ] && echo "all passed" || { echo "SOME FAILED"; tail -30 /inst.log; echo ----; tail -15 /inst2.log; echo ----; tail -12 /inst3.log; }
