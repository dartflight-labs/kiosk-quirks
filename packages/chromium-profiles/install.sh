#!/bin/bash
# Isolated Chromium profiles for a shared kiosk. Core autodarts-chrome reads
# CHROMIUM_PROFILES=1 and calls /usr/local/bin/autodarts-chromium-profiles.
set -euo pipefail
ROOT="${ROOT:-${INSTALL_ROOT:-/opt/autodarts-runner}}"
QUIRK_ID="${QUIRK_ID:-chromium-profiles}"
PKG_DIR="$(cd "$(dirname "$0")" && pwd)"

# shellcheck source=/dev/null
source "${ROOT}/modules/common.sh"
# shellcheck source=/dev/null
source "${ROOT}/modules/quirks.sh"

if ! python3 -c 'import gi; gi.require_version("Gtk", "3.0")' >/dev/null 2>&1; then
  if command -v apt-get >/dev/null 2>&1; then
    apt-get install -y python3-gi gir1.2-gtk-3.0 >/dev/null
  fi
fi

home="$(kiosk_home)"
group="$(kiosk_group)"
libdir=/usr/local/lib/autodarts-chromium-profiles
install -d -m 0755 "$libdir"
install -m 0755 "${PKG_DIR}/helper.py" "${libdir}/helper.py"
install -m 0755 "${PKG_DIR}/autodarts-chromium-profiles" /usr/local/bin/autodarts-chromium-profiles
quirk_track_path "$QUIRK_ID" "${libdir}/helper.py"
quirk_track_path "$QUIRK_ID" /usr/local/bin/autodarts-chromium-profiles

quirk_write_conf_d "$QUIRK_ID" "CHROMIUM_PROFILES=1"

run_as "$KIOSK_USER" /usr/local/bin/autodarts-chromium-profiles seed
chown -R "${KIOSK_USER}:${group}" \
  "${home}/.config/autodarts-chromium-profiles.json" \
  "${home}/.config/autodarts-kiosk-chromium" \
  "${home}/.config/autodarts-kiosk-chromium.d" 2>/dev/null || true

quirk_install_desktop_entry "$QUIRK_ID" desktop "switch" \
  "Switch profile" "Profil wechseln" \
  "/usr/local/bin/autodarts-chromium-profiles switch" \
  "system-users"

log "Chromium profiles quirk enabled (Desktop: Switch profile)"
