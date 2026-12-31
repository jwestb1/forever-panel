#!/bin/bash
# Forever Panel updater: brings the ForeverCore checkout up to date with upstream and rolls it out.
#
#   update.sh install [countdown_seconds]   back up DBs, merge upstream, build, stop, install, start
#                                           (run it again after an interruption: it resumes)
#   update.sh rollback [countdown_seconds]  put back the binaries and source from before the last update
#   update.sh recover                       after an interruption while the servers were down: get a
#                                           complete set of binaries in place and start them
#
# The panel starts this script and shows its progress (update-state.json) and output (update.log), both in
# the data folder. "Up to date" is judged by the installed program (its --version), not by the source checkout.
# Local commits on the checkout's branch are kept: upstream is merged into them. Nothing is ever pushed anywhere.

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export FOREVER_PANEL_DATA="${FOREVER_PANEL_DATA:-$HERE}"
panel() { python3 -I "$HERE/panel.py" "$@"; }

# SRC BUILD SRV DATA BACKUPS WORLD BNET UPSTREAM_REMOTE UPSTREAM_BRANCH JOBS KEEP_BACKUPS
settings=$(panel --shell-env) || { echo "could not read panel.json"; exit 1; }
eval "$settings"
[[ -n "$SRC" && -n "$BUILD" && -n "$SRV" ]] || { echo "source_dir, build_dir and server_dir must be set in panel.json"; exit 1; }
UPSTREAM="$UPSTREAM_REMOTE/$UPSTREAM_BRANCH"
STAGE="$DATA/update-stage"
STATE="$DATA/update-state.json"
PREV="$DATA/update-prev.json"
POLL="${POLL:-6}"            # seconds between "is it up yet" checks

ACTION="${1:-}"
DELAY="${2:-60}"
[[ "$DELAY" =~ ^[0-9]+$ ]] || DELAY=60

# ----------------------------------------------------------------- helpers
json_str() { python3 -I -c 'import json,sys; print(json.dumps(sys.argv[1]))' "$1"; }
json_get() {  # json_get <file> <key>
    python3 -I -c 'import json,sys
try: print(json.load(open(sys.argv[1])).get(sys.argv[2]) or "")
except Exception: print("")' "$1" "$2"
}

phase() {  # phase <name> [detail]
    local detail; detail=$(json_str "${2:-}")
    printf '{"action":"%s","phase":"%s","detail":%s,"t":%s,"pid":%s,"started":%s}\n' \
        "$ACTION" "$1" "$detail" "$(date +%s)" "$$" "$STARTED" > "$STATE.tmp" && mv "$STATE.tmp" "$STATE"
    echo
    echo "=== [$(date '+%F %T')] $1${2:+: $2}"
}

fail() { phase failed "$1"; exit 1; }

installed_commit() {  # the commit the installed build was made from (bnetserver: same build, answers at once; worldserver takes ~20 s)
    local h
    h=$("$SRV/bin/bnetserver" --version 2>/dev/null | grep -oE 'rev\. [0-9a-f]{7,40}' | head -1 | cut -d' ' -f2)
    [[ -n "$h" ]] && git -C "$SRC" rev-parse --verify --quiet "$h^{commit}"
}

world_cmd() {  # send a console command to the running worldserver
    panel --command "$1" >/dev/null 2>&1
}

countdown() {
    if ! systemctl is-active --quiet "$WORLD"; then return; fi
    if (( DELAY > 0 )); then
        phase countdown "players warned, stopping in ${DELAY}s"
        world_cmd "announce The server restarts in $DELAY seconds for an update (a few minutes)."
        world_cmd "notify Server restart in $DELAY seconds for an update."
        local left=$DELAY
        while (( left > 0 )); do
            if (( left == 30 || left == 10 )); then world_cmd "announce Server restart in $left seconds."; fi
            sleep 1; left=$((left - 1))
        done
    fi
    world_cmd "saveall"
    sleep 3
}

stop_units() {
    systemctl --no-ask-password stop "$WORLD" "$BNET" || echo "warning: systemctl stop returned an error"
    local i
    for i in $(seq 1 60); do pgrep -u "$(id -u)" -x worldserver >/dev/null || return 0; sleep 2; done
    echo "warning: worldserver still running after 2 minutes"
    return 1
}

world_is_up() { panel --is-up; }  # asks the worldserver's status endpoint

wait_world_ready() {  # 0 = ready, 1 = exited or timed out
    local i
    for i in $(seq 1 150); do   # up to 15 minutes (database updates can take a while)
        sleep "$POLL"
        systemctl is-active --quiet "$WORLD" || return 1
        world_is_up && return 0
    done
    return 1
}

start_servers() {
    phase starting "starting the world server (database updates run now)"
    systemctl --no-ask-password start "$WORLD" || return 1
    wait_world_ready || return 1
    phase starting "starting the login server"
    systemctl --no-ask-password start "$BNET" || return 1
    sleep 3
    systemctl is-active --quiet "$BNET"
}

swap_in() {  # swap_in <source file> <name>: replaces bin/<name> in one step, never half-written
    cp -f "$1" "$SRV/bin/$2.new" && mv -f "$SRV/bin/$2.new" "$SRV/bin/$2"
}

restore_binaries() {
    local b
    for b in worldserver bnetserver; do
        [[ -f "$SRV/bin/$b.prev" ]] || { echo "no $b.prev to restore"; return 1; }
        swap_in "$SRV/bin/$b.prev" "$b" || return 1
    done
}

put_back_and_start() {  # the "installing" phase makes "recover" redo this if it is interrupted too
    phase installing "putting the previous version back"
    stop_units
    restore_binaries
    start_servers
}

accept_new_client_builds() {  # add client builds that the update taught the auth DB to Realm.AlsoAcceptBuilds
    local old="$1" new="$2" realm builds b f cur
    realm=$(panel --realm-build 2>/dev/null)
    builds=$(git -C "$SRC" diff --name-only "$old" "$new" -- sql | grep -oE '_auth_classic_[0-9]{5}\.sql$' | grep -oE '[0-9]{5}' | sort -u)
    [[ -z "$builds" ]] && return 0
    for f in "$SRV/etc/bnetserver.conf" "$SRV/etc/worldserver.conf"; do
        cur=$(grep -E '^Realm\.AlsoAcceptBuilds' "$f" | head -1 | sed -E 's/^[^"]*"([^"]*)".*/\1/')
        local list="$cur"
        for b in $builds; do
            [[ "$b" == "$realm" ]] && continue
            [[ ",$list," == *",$b,"* ]] && continue
            list="${list:+$list,}$b"
        done
        if [[ "$list" != "$cur" ]]; then
            if grep -qE '^Realm\.AlsoAcceptBuilds' "$f"; then
                sed -i -E "s/^Realm\.AlsoAcceptBuilds.*/Realm.AlsoAcceptBuilds = \"$list\"/" "$f"
            else
                printf '\nRealm.AlsoAcceptBuilds = "%s"\n' "$list" >> "$f"
            fi
            echo "$(basename "$f"): Realm.AlsoAcceptBuilds = \"$list\" (new client builds from this update)"
        fi
    done
}

# ----------------------------------------------------------------- lock
exec 9>"$DATA/update.lock"
if ! flock -n 9; then echo "Another update is already running."; exit 2; fi
STARTED=$(date +%s)
PRIOR=$(json_get "$STATE" phase)   # where the last run ended; a busy phase here means it was interrupted

# ----------------------------------------------------------------- install
clean_interrupted_merge() {
    echo "The last update was interrupted while merging; cleaning that up first."
    git diff HEAD 2>/dev/null | gzip > "$DATA/update-interrupted-merge.patch.gz"
    rm -f .git/index.lock
    git merge --abort 2>/dev/null || git reset --hard --quiet HEAD
    # files the merge had already written but not recorded would block the next merge
    git diff --name-only --no-renames --diff-filter=A -z HEAD "$UPSTREAM" | while IFS= read -r -d '' f; do
        if [[ -f "$f" ]] && ! git ls-files --error-unmatch -- "$f" >/dev/null 2>&1; then rm -f -- "$f"; fi
    done
}

drop_last_objects() {  # files being written when the power went may be incomplete: rebuild the newest ones
    local newest
    newest=$(find "$BUILD" -type f \( -name '*.o' -o -name '*.a' \) -printf '%T@\n' | sort -n | tail -1 | cut -d. -f1)
    [[ -n "$newest" ]] || return 0
    echo "Resuming the compile; rebuilding what was made in the last 2 minutes before the interruption:"
    find "$BUILD" -type f \( -name '*.o' -o -name '*.a' \) -newermt "@$((newest - 120))" -print -delete | wc -l
}

copy_support_files() {  # everything except the two servers; your own .conf files are never overwritten
    local from="$STAGE$SRV" f rel
    (cd "$from" && find . -type f -o -type l) | while read -r rel; do
        rel="${rel#./}"; f="$SRV/$rel"
        case "$rel" in
            bin/worldserver|bin/bnetserver) continue ;;
            etc/worldserver.conf.d/zz-0-playerbot-defaults.conf) ;;   # belongs to the release
            *.conf) [[ -e "$f" ]] && continue ;;
        esac
        mkdir -p "$(dirname "$f")" && cp -a "$from/$rel" "$f.new" && mv -f "$f.new" "$f" || echo "warning: could not copy $rel"
    done
}

do_install() {
    cd "$SRC" || fail "source folder $SRC not found"

    phase checking "fetching $UPSTREAM"
    [[ "$PRIOR" == merging ]] && clean_interrupted_merge
    if [[ -n "$(git status --porcelain --untracked-files=no)" ]]; then
        fail "the source checkout has uncommitted changes; commit or stash them first"
    fi
    git fetch --quiet "$UPSTREAM_REMOTE" "$UPSTREAM_BRANCH" || fail "git fetch failed (no internet?)"
    local old new_up
    old=$(installed_commit)
    [[ -n "$old" ]] || fail "could not tell which version is installed (bnetserver --version)"
    if git merge-base --is-ancestor "$UPSTREAM" "$old"; then
        phase done "already up to date ($(git rev-parse --short "$old"))"
        exit 0
    fi
    new_up=$(git rev-parse --short "$UPSTREAM")
    echo "Installed: $(git log -1 --format='%h %cs %s' "$old")"
    echo "Upstream:  $(git log -1 --format='%h %cs %s' "$UPSTREAM")"
    echo "New upstream changes:"
    git log --first-parent --format='  %h %cs %s' "$old..$UPSTREAM" | cut -c1-220 | head -60

    phase backup "dumping the auth, characters, world and hotfixes databases"
    local name dir; name="$(date +%F_%H%M)_pre-$new_up"; dir="$BACKUPS/$name"
    mkdir -p "$BACKUPS" && chmod 700 "$BACKUPS"
    rm -rf -- "$BACKUPS/unfinished"
    mkdir "$BACKUPS/unfinished" || fail "cannot create the backup folder"
    local db
    for db in auth characters world hotfixes; do
        panel --dump "$db" 2>/dev/null | gzip -1 > "$BACKUPS/unfinished/$db.sql.gz"
        local st=("${PIPESTATUS[@]}")
        [[ ${st[0]} -eq 0 && ${st[1]} -eq 0 ]] || fail "backup of the $db database failed"
    done
    [[ -e "$dir" ]] && dir="$dir-$$"
    mv "$BACKUPS/unfinished" "$dir" || fail "could not finish the backup"
    du -sh "$dir"
    # keep only the newest backups this script made
    ls -1dt "$BACKUPS"/*_pre-* 2>/dev/null | tail -n +$((KEEP_BACKUPS + 1)) | while read -r d; do
        echo "removing old backup $d"; rm -rf -- "$d"
    done

    if git merge-base --is-ancestor "$UPSTREAM" HEAD; then
        echo; echo "The source already has this update merged (an earlier run did not finish); continuing with the compile."
    else
        phase merging "merging $UPSTREAM ($new_up) into $(git branch --show-current)"
        if ! git -c user.name="Forever Panel" -c user.email="panel@localhost" merge --no-edit "$UPSTREAM"; then
            git merge --abort 2>/dev/null
            fail "the update conflicts with your local changes; nothing was changed"
        fi
    fi

    phase building "compiling with $JOBS jobs (often 30-90 minutes; the game stays up meanwhile)"
    cd "$BUILD" || fail "build folder $BUILD not found"
    [[ "$PRIOR" == building ]] && drop_last_objects
    if ! cmake .. > "$DATA/update-cmake.log" 2>&1; then
        tail -30 "$DATA/update-cmake.log"
        fail "cmake failed; the server was not touched (see update-cmake.log)"
    fi
    nice -n 10 make -j"$JOBS" 2>&1 | tee "$DATA/update-build.log" \
        | grep --line-buffered -E '^\[ *[0-9]+%\] (Built target|Linking)|error:|Error [0-9]'
    local rc=${PIPESTATUS[0]}
    if [[ $rc -ne 0 ]]; then
        grep -m 20 -E 'error:' "$DATA/update-build.log"
        fail "the build failed; the server was not touched (see update-build.log)"
    fi

    # Get everything ready while the game still runs, so the downtime is only two file swaps.
    phase building "preparing the new files"
    rm -rf -- "$STAGE"
    if ! DESTDIR="$STAGE" cmake --install . > "$DATA/update-install.log" 2>&1; then
        tail -20 "$DATA/update-install.log"
        fail "preparing the new files failed; the server was not touched"
    fi
    local b
    for b in worldserver bnetserver; do
        "$STAGE$SRV/bin/$b" --version || fail "the new $b does not run; the server was not touched"
    done
    rm -f "$PREV"
    for b in worldserver bnetserver; do
        cp -f "$SRV/bin/$b" "$SRV/bin/$b.prev.new" && mv -f "$SRV/bin/$b.prev.new" "$SRV/bin/$b.prev" \
            || fail "could not keep a copy of the old $b; the server was not touched"
    done
    printf '{"commit":"%s","t":%s,"backup":%s}\n' "$old" "$(date +%s)" "$(json_str "$dir")" > "$PREV"
    sync

    countdown
    phase stopping "stopping the world and login servers"
    stop_units

    phase installing "installing the new build"
    for b in worldserver bnetserver; do
        if ! swap_in "$STAGE$SRV/bin/$b" "$b"; then
            put_back_and_start
            fail "installing $b failed; the old version was put back"
        fi
    done
    copy_support_files
    accept_new_client_builds "$old" HEAD
    sync

    if ! start_servers; then
        echo "The new build did not start. Putting the previous binaries back."
        put_back_and_start || fail "the new build did not start, and the previous version did not come up either; check the Server log"
        fail "the new build failed to start; the previous version is running again (database updates it applied stay)"
    fi
    rm -rf -- "$STAGE"
    phase done "updated to $(git -C "$SRC" log -1 --format='%h' HEAD) (upstream $new_up)"
}

# ----------------------------------------------------------------- rollback
do_rollback() {
    phase checking "looking for the previous version"
    [[ -f "$SRV/bin/worldserver.prev" && -f "$SRV/bin/bnetserver.prev" && -f "$PREV" ]] \
        || fail "there is no previous version to go back to"
    local commit b
    commit=$(json_get "$PREV" commit)
    for b in worldserver bnetserver; do cp -f "$SRV/bin/$b" "$SRV/bin/$b.rolledback"; done
    countdown
    phase stopping "stopping the world and login servers"
    stop_units
    phase installing "putting back the previous binaries"
    restore_binaries || fail "could not put back the previous binaries"
    git -C "$SRC" reset --hard --quiet "$commit" && echo "source reset to $(git -C "$SRC" log -1 --format='%h %s' HEAD)"
    rm -f "$PREV"
    start_servers || fail "the previous version did not start; check the Server log"
    phase done "rolled back to $(git -C "$SRC" rev-parse --short HEAD). Database updates from the newer version stay; restore the backup if needed."
}

# ----------------------------------------------------------------- recover
do_recover() {
    local again="Press Install to resume the update."
    case "$PRIOR" in
        stopping)    # nothing was swapped yet
            start_servers || fail "the servers did not start after an interrupted update; check the Server log"
            fail "interrupted before the new version was installed; the servers are running again. $again" ;;
        installing)  # the two servers may be from different versions
            put_back_and_start || fail "the previous version did not start; check the Server log"
            fail "interrupted while installing; the previous version is running again. $again" ;;
        starting)    # both binaries are in place
            if ! start_servers; then
                put_back_and_start || fail "neither version started; check the Server log"
                fail "the version being started did not come up; the previous version is running again"
            fi
            phase done "interrupted while starting; the servers are up now, running $(installed_commit | cut -c1-10)" ;;
        *) echo "nothing to recover (last phase: ${PRIOR:-none})" ;;
    esac
}

case "$ACTION" in
    install) do_install ;;
    rollback) do_rollback ;;
    recover) do_recover ;;
    *) echo "usage: $0 install|rollback|recover [countdown_seconds]"; exit 2 ;;
esac
