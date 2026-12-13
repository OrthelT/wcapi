#!/usr/bin/env bash
# One-time server setup for wcapi-admin. Run it once on the API server, from any directory:
#   sudo /opt/esi-api/app/deploy/wcapi-setup.sh              set up (admin account: you)
#   sudo /opt/esi-api/app/deploy/wcapi-setup.sh --user NAME  set up for another account
#   sudo /opt/esi-api/app/deploy/wcapi-setup.sh --undo       put the old setup back
# Every step is safe to repeat: if the script stops, fix the problem it names and run it again.
#
# Members of wcapi-admin can rename and replace entries in $ETC, so nothing in it is trusted:
# root never follows a symlink there, and the saved service files live in root-only $BACKUP.
set -euo pipefail

APP=/opt/esi-api/app
ETC=/etc/wcapi
OLD_ETC=/etc
UNITS=/etc/systemd/system
BACKUP=/var/lib/wcapi-setup
RULE=/etc/polkit-1/rules.d/48-wcapi-admin.rules
LINK=/usr/local/bin/wcapi-admin

SETTINGS=(esi-api.env wcapi-sync.env)
SERVICES=(esi-api.service wcapi-sync.service)
ONE_SHOTS=(wcapi-fetch.service wcapi-update.service wcapi-rollback.service wcapi-apply.service)

SELF=$(readlink -f -- "${BASH_SOURCE[0]}")
ARGS=("$@")
MODE=install
USER_NAME=""
STEP="starting"
REPORTED=0
# Settings files this run has renamed into root-only $OLD_ETC and not yet put in place:
# name -> where each came from, so a stop can put them back.
declare -A ORIGIN=()

say() { printf '%s\n' "$*"; }

# Prints one sentence and stops. The exit trap stays quiet because the problem was explained.
fail() {
    REPORTED=1
    say "$*" >&2
    exit 1
}

usage() {
    REPORTED=1
    say "Usage: sudo $SELF [--undo] [--user NAME]" >&2
    exit 2
}

# Any stop without a message of ours ends up here: a failed command, Ctrl-C or a dropped SSH.
on_exit() {
    local status=$? again
    again="sudo $SELF${ARGS[*]:+ ${ARGS[*]}}"
    unstage
    if ((status == 0 || REPORTED == 1)); then
        return
    fi
    if ((status == 129 || status == 130 || status == 143)); then
        say "The script was stopped before it finished; run it again to finish: $again" >&2
    else
        say "Stopped while $STEP; read the error above, fix it, then run this again: $again" >&2
    fi
}

parse_args() {
    while (($#)); do
        case $1 in
            --undo) MODE=undo ;;
            --user)
                [[ -n ${2:-} ]] || usage
                USER_NAME=$2
                shift
                ;;
            *) usage ;;
        esac
        shift
    done
}

# A real file, not a symlink: root must never follow a link a group member planted.
plain_file() { [[ -f $1 && ! -L $1 ]]; }

check_user() {
    USER_NAME=${USER_NAME:-${SUDO_USER:-}}
    [[ -n $USER_NAME ]] || fail "Specify the admin account with --user NAME."
    if ! id -u -- "$USER_NAME" >/dev/null 2>&1; then
        fail "There is no account named $USER_NAME on this server; run this again with --user and the right account name."
    fi
    if [[ $(id -u -- "$USER_NAME") == 0 ]]; then
        fail "The admin account can't be root; run this again with --user and your own account name."
    fi
}

# Stops before anything is changed if this does not look like the API server.
check_server() {
    local name
    [[ -d $APP/.git ]] || fail "Can't find $APP. Is this the API server?"
    for name in "${SETTINGS[@]}"; do
        if [[ ! -e $OLD_ETC/$name && ! -e $ETC/$name && ! -L $ETC/$name ]]; then
            fail "Can't find $OLD_ETC/$name. Is this the API server?"
        fi
    done
    for name in "${SERVICES[@]}"; do
        [[ -e $UNITS/$name || -e $BACKUP/$name ]] || fail "Can't find $UNITS/$name. Is this the API server?"
    done
    [[ -d $(dirname "$RULE") ]] || fail "Can't find $(dirname "$RULE"). Is polkit installed?"
}

staged() { printf '%s/.%s.wcapi-setup' "$OLD_ETC" "$1"; }

# Puts every file this run staged back where it came from. Never stops the script.
unstage() {
    local name
    for name in "${!ORIGIN[@]}"; do
        if [[ -e $(staged "$name") || -L $(staged "$name") ]]; then
            mv -T -- "$(staged "$name")" "${ORIGIN[$name]}" 2>/dev/null || true
        fi
    done
    ORIGIN=()
}

# A run cut off without its exit trap (power loss, kill -9) can leave a staged file behind.
# If it is the only copy it goes back to $OLD_ETC, from where either mode carries on normally.
recover_staged() {
    local name
    for name in "${SETTINGS[@]}"; do
        [[ -e $(staged "$name") || -L $(staged "$name") ]] || continue
        if [[ -e $ETC/$name || -L $ETC/$name || -e $OLD_ETC/$name || -L $OLD_ETC/$name ]]; then
            fail "$(staged "$name") is left over from an earlier run that was cut off, but $name exists too; ask for help."
        fi
        mv -T -- "$(staged "$name")" "$OLD_ETC/$name"
        say "Put $name back in $OLD_ETC; an earlier run was cut off while moving it."
    done
}

# Moves both settings files to folder $1 with owner $2 and mode $3. Each file is renamed into
# root-only $OLD_ETC first (a rename moves the entry and never follows a link), checked and fixed
# there, then renamed into place with mv -T, which replaces a planted link and refuses a planted
# folder. If either file is not a plain file, both go back where they were and the script stops,
# so nothing that can fail sits between the first file landing and the caller's daemon-reload.
move_settings() {
    local dest=$1 owner=$2 mode=$3 name bad=""
    for name in "${SETTINGS[@]}"; do
        if [[ -e $ETC/$name || -L $ETC/$name ]]; then
            ORIGIN[$name]=$ETC/$name
        elif [[ -e $OLD_ETC/$name || -L $OLD_ETC/$name ]]; then
            ORIGIN[$name]=$OLD_ETC/$name
        else
            unstage
            fail "Can't find $ETC/$name or $OLD_ETC/$name, so the script stopped without changing the settings; ask for help."
        fi
        mv -T -- "${ORIGIN[$name]}" "$(staged "$name")"
    done
    for name in "${SETTINGS[@]}"; do
        if ! plain_file "$(staged "$name")"; then
            bad=${ORIGIN[$name]}
        fi
    done
    if [[ -n $bad ]]; then
        unstage
        fail "$bad is not a plain file (someone may have replaced it), so the script stopped without changing it; ask for help."
    fi
    for name in "${SETTINGS[@]}"; do
        # A file coming in fresh from $OLD_ETC: an old .bak beside it could bring back a token
        # that was revoked while setup was undone.
        if [[ $dest == "$ETC" && ${ORIGIN[$name]} == "$OLD_ETC/$name" ]]; then
            rm -f -- "$ETC/$name.bak" 2>/dev/null || true
        fi
        chown "$owner" "$(staged "$name")"
        chmod "$mode" "$(staged "$name")"
    done
    for name in "${SETTINGS[@]}"; do
        mv -T -- "$(staged "$name")" "$dest/$name"
    done
    ORIGIN=()
}

# An update or put-back running now would reinstall service files behind this script's back.
check_no_job_running() {
    local unit state
    for unit in wcapi-update.service wcapi-rollback.service wcapi-apply.service; do
        state=$(systemctl show -P ActiveState "$unit" 2>/dev/null || true)
        if [[ $state == activating ]]; then
            fail "An update or put-back is running right now; wait a few minutes, then run this again."
        fi
    done
}

both_active() {
    systemctl is-active --quiet esi-api.service && systemctl is-active --quiet wcapi-sync.service
}

# Restarts both services and waits up to 30 seconds for both to be active on polls 3 seconds
# apart, so a service that crashes right after starting does not count. On failure prints each
# stopped service's last 20 log lines and returns 1. Called as an if condition, where set -e is
# off, so it checks the outcome itself.
restart_services() {
    local unit tries streak=0 stopped=()
    systemctl restart wcapi-sync.service esi-api.service || true
    for ((tries = 0; tries < 30; tries++)); do
        if both_active; then
            streak=$((streak + 1))
            ((streak < 4)) || return 0
        else
            streak=0
        fi
        sleep 1
    done
    for unit in "${SERVICES[@]}"; do
        systemctl is-active --quiet "$unit" || stopped+=("$unit")
    done
    if ((${#stopped[@]} == 0)); then
        stopped=("${SERVICES[@]}")
    fi
    for unit in "${stopped[@]}"; do
        say "$unit did not keep running for 30 seconds; these are its last 20 log lines:"
        journalctl -u "$unit" -n 20 --no-pager || true
    done
    return 1
}

install_mode() {
    local name entries file

    check_user
    check_server
    check_no_job_running

    STEP="getting the latest version from GitHub"
    say "Getting the latest version from GitHub and installing it; this can take a minute."
    sudo -u api -H git -C "$APP" pull --quiet --ff-only
    STEP="installing the packages"
    sudo -u api -H env UV_PYTHON_INSTALL_DIR=/opt/esi-api/python UV_PYTHON_PREFERENCE=only-managed \
        /usr/local/bin/uv sync --quiet --directory "$APP" --frozen --no-dev --compile-bytecode
    if [[ ! -x $APP/.venv/bin/wcapi-admin ]] ||
        [[ ! -e $APP/deploy/48-wcapi-admin.rules && ! -L $APP/deploy/48-wcapi-admin.rules ]]; then
        fail "The latest version on GitHub does not include wcapi-admin yet; merge it into main first, then run this again."
    fi
    for file in "$APP/deploy/48-wcapi-admin.rules" "${SERVICES[@]/#/$APP/deploy/}" "${ONE_SHOTS[@]/#/$APP/deploy/}"; do
        plain_file "$file" || fail "$file is missing or is not a plain file, so setup stopped; ask for help."
    done

    STEP="setting up the group wcapi-admin"
    groupadd -f wcapi-admin
    usermod -aG wcapi-admin "$USER_NAME"
    say "The account $USER_NAME is in the group wcapi-admin."

    STEP="creating $ETC and $BACKUP"
    install -d -o root -g wcapi-admin -m 2770 "$ETC"
    install -d -o root -g root -m 700 "$BACKUP"
    say "The settings folder $ETC is ready."

    # Saved before anything changes the services, so --undo always has them to put back.
    STEP="saving the current service files"
    for name in "${SERVICES[@]}"; do
        if [[ ! -e $BACKUP/$name ]]; then
            cp -p -- "$UNITS/$name" "$BACKUP/$name"
        fi
    done
    say "The current service files are saved in $BACKUP, so --undo can put them back."

    STEP="marking the checkout as safe for git"
    entries=$(git config --system --get-all safe.directory || true)
    if ! grep -qxF -- "$APP" <<<"$entries"; then
        git config --system --add safe.directory "$APP"
    fi
    say "Git trusts $APP for every account."

    STEP="creating the wcapi-admin command"
    ln -sfn "$APP/.venv/bin/wcapi-admin" "$LINK"
    say "The command $LINK is in place."

    # From the settings move to daemon-reload the loaded services point at files that have
    # moved, so only these few steps sit in between. Unit files go before the rule: while the
    # rule is in place and a job's file is missing, a member could start a transient unit with
    # that job's name.
    STEP="moving the settings files"
    move_settings "$ETC" root:wcapi-admin 660
    STEP="installing the service files and the permission rule"
    for file in "$APP"/deploy/*.service; do
        if plain_file "$file"; then
            install -m 644 -o root -g root "$file" "$UNITS/$(basename "$file")"
        else
            say "Skipped $file because it is not a plain file."
        fi
    done
    install -m 644 -o root -g root "$APP/deploy/48-wcapi-admin.rules" "$RULE"
    systemctl daemon-reload
    say "The settings files are in $ETC, and the new service files and the permission rule are installed."

    STEP="restarting the services"
    say "Restarting the API and the data sync; this takes up to 30 seconds."
    if ! restart_services; then
        fail "Nothing else was changed. To go back, run: sudo $SELF --undo"
    fi

    say "Setup is complete. Disconnect and reconnect, then run: wcapi-admin"
}

undo_mode() {
    local name unit

    if [[ ! -e $BACKUP/esi-api.service ]]; then
        say "Nothing to undo."
        exit 0
    fi
    # A server deployed fresh had its settings in $ETC from the start: putting its saved service
    # files back and moving the settings to $OLD_ETC would leave both services unable to start.
    if grep -q "^EnvironmentFile=$ETC/" "$BACKUP/esi-api.service"; then
        fail "This server had its settings in $ETC from the start, so there is no older setup to go back to; undo changed nothing."
    fi
    check_no_job_running

    # The rule goes first, so nobody can start a job while the old files are put back.
    STEP="removing the permission rule and the wcapi-admin command"
    rm -f -- "$RULE" "$LINK"
    say "The permission rule and the command $LINK are removed."

    STEP="putting back the previous service files"
    for name in "${SERVICES[@]}"; do
        if [[ -e $BACKUP/$name ]]; then
            install -m 644 -o root -g root "$BACKUP/$name" "$UNITS/$name"
        else
            say "There is no saved copy of $name, so the installed one was left in place."
        fi
    done
    for unit in "${ONE_SHOTS[@]}"; do
        rm -f -- "${UNITS:?}/$unit"
    done
    say "The previous service files are back and the wcapi-admin jobs are removed."

    STEP="moving the settings files back"
    move_settings "$OLD_ETC" root:root 600
    systemctl daemon-reload
    say "The settings files are back in $OLD_ETC, readable by root only."

    STEP="restarting the services"
    say "Restarting the API and the data sync; this takes up to 30 seconds."
    if ! restart_services; then
        fail "The previous service files are back in place, but the services did not start; ask for help."
    fi

    STEP="removing $BACKUP"
    rm -rf -- "$BACKUP"
    if rmdir -- "$ETC" 2>/dev/null; then
        say "The folder $ETC is removed."
    elif [[ -d $ETC ]]; then
        say "The folder $ETC was left in place because it still holds old settings backups that contain passwords; to delete them, run: sudo rm -r $ETC"
    fi

    say "Undo is complete. The group wcapi-admin, the git safe.directory entry and the installed version were left as they are."
}

main() {
    parse_args "$@"
    if [[ $(id -u) != 0 ]]; then
        REPORTED=1
        say "Run this with sudo." >&2
        exit 1
    fi
    trap on_exit EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM
    cd /
    recover_staged
    if [[ $MODE == undo ]]; then
        undo_mode
    else
        install_mode
    fi
}

# Everything above is only definitions, so bash has read the whole file before step 1 pulls
# a new copy of it. Sourcing the file (the tests do) defines the functions without running.
if ! (return 0 2>/dev/null); then
    main "$@"
fi
