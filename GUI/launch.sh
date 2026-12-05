#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# launch.sh — convenience wrapper around ./dashboard_visualizer.
#
# There is no second window or process to launch anymore: the terminal
# panel is rendered inside the same GL window as the Emberflux ribbon and HUD (see
# terminal.h), not a separate Kitty process a window manager has to place.
# This script just checks the binary exists, reminds about DASH_LOCATION,
# and execs the real binary with whatever flags you pass through.
#
# USAGE:
#   ./launch.sh                                    # fullscreen Emberflux dashboard, defaults
#   DASH_LOCATION="Austin, TX" ./launch.sh
#   ./launch.sh --viewport-size 700 --idle-fps 8    # flags forward straight through
#
# You can also just run ./dashboard_visualizer directly — this script adds
# nothing beyond the DASH_LOCATION reminder and the exists-check.
# ---------------------------------------------------------------------------
set -uo pipefail
cd "$(dirname "$0")"

BIN="./emberflux"

if [[ ! -x "$BIN" ]]; then
    echo "error: $BIN not found or not executable. Run ./build.sh first." >&2
    exit 1
fi

if [[ -z "${DASH_LOCATION:-}" ]]; then
    echo "note: DASH_LOCATION is not set - the top-right HUD panel will show a placeholder."
    echo "      export DASH_LOCATION=\"City, ST\"  (or pass --location \"City, ST\")"
fi

if [[ ! -f "$HOME/.config/dashboard_visualizer/config.conf" && ! -f "./dashboard.conf" ]]; then
    echo "note: no config file found - using built-in defaults (fps, visualizer render scale,"
    echo "      terminal/clock/panel sizes, etc). See dashboard.conf.example to customize;"
    echo "      copy it to ~/.config/dashboard_visualizer/config.conf or ./dashboard.conf."
fi

exec "$BIN" "$@"
