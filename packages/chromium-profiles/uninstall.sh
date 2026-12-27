#!/bin/bash
set -euo pipefail
ROOT="${ROOT:-${INSTALL_ROOT:-/opt/autodarts-runner}}"
QUIRK_ID="${QUIRK_ID:-chromium-profiles}"
# shellcheck source=/dev/null
source "${ROOT}/modules/common.sh"
# shellcheck source=/dev/null
source "${ROOT}/modules/quirks.sh"

ENV_FILE=/etc/autodarts-runner.env
if [[ -f "$ENV_FILE" ]]; then
  # shellcheck disable=SC1090
  source "$ENV_FILE"
fi
resolve_kiosk_user 2>/dev/null || true

if [[ -n "${KIOSK_USER:-}" ]] && command -v autodarts-chromium-profiles >/dev/null 2>&1; then
  run_as "$KIOSK_USER" autodarts-chromium-profiles wipe-guest || true
fi

# Persistent Chromium profiles and the picker registry stay on disk.
rmdir /usr/local/lib/autodarts-chromium-profiles 2>/dev/null || true
echo "Chromium profiles drop-ins removed; saved profiles were left in place."
