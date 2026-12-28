#!/usr/bin/env bash
# Builds the native folder engine: dasma/_lib/fs_helper  (pure C++17 + POSIX, only g++ or clang++ needed).
# Usage: build.sh [check|build]   — prints one JSON line.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="$HERE/../../_lib/fs_helper"
cxx=""; for c in g++ clang++; do command -v "$c" >/dev/null 2>&1 && { cxx="$c"; break; }; done
works() { [ -x "$OUT" ] && "$OUT" ping >/dev/null 2>&1; }
case "${1:-check}" in
  check) printf '{"ok":true,"ready":%s,"compiler":"%s"}\n' "$(works && echo true || echo false)" "$cxx" ;;
  build)
    [ -n "$cxx" ] || { printf '{"ok":false,"error":"no C++ compiler (sudo pacman -S gcc)"}\n'; exit 1; }
    mkdir -p "$(dirname "$OUT")"
    "$cxx" -O2 -std=c++17 -pthread -static-libstdc++ -static-libgcc -o "$OUT.tmp" "$HERE/fs_helper.cpp"
    mv -f "$OUT.tmp" "$OUT"
    works && printf '{"ok":true,"ready":true}\n' || { printf '{"ok":false,"error":"built binary failed its self-check"}\n'; exit 1; } ;;
  *) echo "usage: $0 {check|build}" >&2; exit 1 ;;
esac
