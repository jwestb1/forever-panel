#!/bin/bash
# Installs Forever Panel in two throwaway Docker containers next to a stand-in game server and checks it.
# Needs Docker. Touches nothing outside the containers.  Usage: tests/container/run.sh
set -e
cd "$(dirname "$0")/../.."; IMG=forever-panel-test; T=$(mktemp -d)
docker build -q -t $IMG -f tests/container/Dockerfile . >/dev/null
trap 'docker rm -f fp-test-1 fp-test-2 >/dev/null 2>&1; rm -rf "$T"' EXIT
start() {
    docker rm -f "$1" >/dev/null 2>&1 || true
    docker run -d --name "$1" --memory 1200m --cgroupns=private --cap-add SYS_ADMIN --security-opt apparmor=unconfined \
        --security-opt seccomp=unconfined --tmpfs /run $IMG >/dev/null
    docker cp -q . "$1:/repo"; docker exec "$1" chown -R root:root /repo
    for _ in $(seq 60); do docker exec "$1" test -e /test/db.done && return; sleep 1; done; return 1
}
updates() { start fp-test-1 && docker exec fp-test-1 bash -c 'cd /repo && echo test-password-1 | ./install.sh --yes --bind 127.0.0.1 --password-stdin >/inst.log 2>&1 || tail -20 /inst.log; bash tests/container/check-updates.sh'; }
installs() { start fp-test-2 && docker exec fp-test-2 bash /repo/tests/container/check-install.sh; }
updates > "$T/1" 2>&1 & installs > "$T/2" 2>&1 & wait || true
echo "Updates and web API"; cat "$T/1"; echo "Installing"; cat "$T/2"
[[ $(grep -c '^all passed' "$T/1" "$T/2" | grep -c ':1') == 2 ]]
