#!/bin/bash
# Open the native Mac app at login. Run by com.kitchenos.mac-app.
#
# Calendar availability and Reminders/Calendar work sync only while this app is
# running. Launch Services (`open`) starts it, rather than exec'ing its binary,
# so that it runs as com.kitchenos.siri with its own privacy identity, and so
# that an already-running copy is reused instead of duplicated.
#
# A nonzero exit makes launchd retry (see the plist's KeepAlive). Quitting the
# app is not a failure: this script has already exited 0 by then.
set -uo pipefail

APP="${KITCHENOS_MAC_APP:-$HOME/Applications/KitchenOS Native.app}"
OPEN="${KITCHENOS_OPEN_BIN:-/usr/bin/open}"

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*"; }

if [ ! -d "$APP" ]; then
    log "ERROR: app not found: $APP"
    exit 1
fi

# -g: don't take focus from whatever is in front at login.
if "$OPEN" -g -a "$APP"; then
    log "opened: $APP"
else
    status=$?
    log "ERROR: open failed ($status): $APP"
    exit 1
fi
