#!/bin/sh
# Opens wcapi-admin on the API server over SSH. Install on the workstation with:
#   install -m 755 deploy/wcapi-admin-launcher.sh ~/.local/bin/wcapi-admin
# Usage: wcapi-admin            open the admin tool on the server
#        wcapi-admin --rescue   put back the previous version without opening the tool
# Set WCAPI_ADMIN_HOST to your SSH destination. Plain POSIX sh: runs under dash and macOS /bin/sh.

if ! command -v ssh >/dev/null 2>&1; then
    echo "ssh is not installed on this computer." >&2
    exit 1
fi

HOST=${WCAPI_ADMIN_HOST:-}
case $HOST in
    '' | -*)
        echo "Set WCAPI_ADMIN_HOST to your SSH destination (user@host or SSH alias)." >&2
        exit 1
        ;;
esac

# Sent as one fixed command. wcapi-apply is a one-shot, so while it runs systemctl reports it as
# "activating", which is-active does not count as active; hence the ActiveState check.
# If the rollback itself fails, "not-put-back" makes the output differ from two "active" lines.
RESCUE='systemctl --no-ask-password start wcapi-rollback.service && sleep 2 && while [ "$(systemctl show -P ActiveState wcapi-apply.service)" = activating ]; do sleep 1; done || echo not-put-back; systemctl is-active esi-api.service wcapi-sync.service'

# Notices a dead connection within about 45 seconds instead of hanging.
KEEPALIVE='ServerAliveInterval=15'

NO_CONNECTION='Could not connect to the server. Check your network connection and try again.'

if [ "${1:-}" != "--rescue" ]; then
    status=0
    ssh -o "$KEEPALIVE" -t "$HOST" env TERM=xterm-256color /usr/local/bin/wcapi-admin "$@" || status=$?
    case $status in
        255)
            echo "$NO_CONNECTION" >&2
            exit 1
            ;;
        127)
            echo "The admin tool is not set up on the server yet; run the setup script first." >&2
            exit 1
            ;;
    esac
    exit "$status"
fi

printf 'Put back the previous version and restart? [y/N] '
answer=
IFS= read -r answer || :
case $answer in
    y | Y) ;;
    *)
        echo "Nothing was changed."
        exit 0
        ;;
esac

echo "Putting back the previous version. This can take a few minutes."
status=0
output=$(ssh -o "$KEEPALIVE" "$HOST" "$RESCUE") || status=$?
if [ "$status" -eq 255 ]; then
    echo "$NO_CONNECTION" >&2
    exit 1
fi

both_active='active
active'
if [ "$output" = "$both_active" ]; then
    echo "Done. The API and the data sync are running."
else
    echo "The previous version could not be put back. Ask for help; the services may be stopped."
    exit 1
fi
