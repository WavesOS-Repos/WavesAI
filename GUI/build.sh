#!/bin/bash
# Builds Emberflux (raylib) with the embedded terminal + system/network HUD.
#
# Arch:  sudo pacman -S --needed base-devel pkgconf raylib libpulse libvterm ttf-dejavu
set -e
cd "$(dirname "$0")"

RL_CFLAGS="$(pkg-config --cflags raylib 2>/dev/null || true)"
RL_LIBS="$(pkg-config --libs raylib 2>/dev/null || echo -lraylib)"
VT_CFLAGS="$(pkg-config --cflags vterm 2>/dev/null || true)"
VT_LIBS="$(pkg-config --libs vterm 2>/dev/null || echo -lvterm)"

echo "Building Emberflux..."
g++ -std=c++17 -O2 -fno-math-errno -Wall -Wextra $RL_CFLAGS $VT_CFLAGS -o emberflux main.cpp \
    $RL_LIBS $VT_LIBS -lpulse -lpulse-simple -lutil -ldl -lm -lpthread
echo "Done -> ./emberflux"
echo ""
echo "Run with:"
echo "  ./emberflux                       (add --fullscreen, --location \"City, ST\", --font PATH)"
echo "  DASH_LOCATION=\"Austin, TX\" ./emberflux"
echo "  ./emberflux --demo                (fake music, no audio needed)"
echo "  ./emberflux \$(pactl get-default-sink).monitor"
