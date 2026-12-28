#!/bin/sh
# Dasma installer for Arch Linux.
#
#   curl -fsSL https://raw.githubusercontent.com/BOSONwww/Dasma/main/install.sh | sh
#
# Or from a clone:  ./install.sh
# Options: --dry-run   print what would happen, change nothing
# Env:     DASMA_PREFIX=/some/prefix   install under a prefix (for testing)
set -eu

REPO="BOSONwww/Dasma"
PREFIX="${DASMA_PREFIX:-/usr}"
DRY_RUN=0
[ "${1:-}" = "--dry-run" ] && DRY_RUN=1

say() { printf '%s\n' "$*"; }
run() {
    if [ "$DRY_RUN" = 1 ]; then say "would run: $*"; else "$@"; fi
}

# --- find the source tree -------------------------------------------------
SCRIPT_DIR=""
case "$0" in
    */*) SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd) ;;
esac

if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/dasma/__init__.py" ]; then
    SRC="$SCRIPT_DIR"
    say "Installing Dasma from $SRC"
else
    TMP=$(mktemp -d)
    trap 'rm -rf "$TMP"' EXIT
    say "Downloading Dasma from github.com/$REPO ..."
    run curl -fsSL "https://codeload.github.com/$REPO/tar.gz/refs/heads/main" -o "$TMP/dasma.tar.gz"
    SRC="$TMP/Dasma-main"
    if [ "$DRY_RUN" = 0 ]; then
        tar -xzf "$TMP/dasma.tar.gz" -C "$TMP"
        # The tarball's top-level directory keeps the repository's exact
        # case (e.g. "Dasma-main"), so detect it instead of assuming it:
        # pick the extracted directory that actually contains the source.
        SRC=""
        for d in "$TMP"/*/; do
            if [ -f "${d}dasma/__init__.py" ]; then
                SRC=${d%/}
                break
            fi
        done
        if [ -z "$SRC" ]; then
            say "Downloaded archive did not contain the Dasma source tree."
            exit 1
        fi
    fi
fi

# --- dependencies ----------------------------------------------------------
DEPS="python python-pyqt6 qt6-svg qt6-multimedia gcc curl"
OPTIONAL="qt6-wayland poppler ffmpeg qpdf 7zip unrar libreoffice-fresh"

if [ "$PREFIX" = "/usr" ]; then
    if ! command -v pacman >/dev/null 2>&1 && [ "$DRY_RUN" = 0 ]; then
        say "Dasma needs Arch Linux (pacman was not found)."
        say "On other systems, clone the repo and run: python -m dasma"
        exit 1
    fi
    say "Installing dependencies with pacman (you may be asked for your password)..."
    # shellcheck disable=SC2086
    run sudo pacman -S --needed --noconfirm $DEPS
    say "Installing optional preview tools (failures here are OK)..."
    # shellcheck disable=SC2086
    run sudo pacman -S --needed --noconfirm $OPTIONAL || say "Some optional tools were skipped; Dasma still works."
    SUDO="sudo"
else
    SUDO=""
    say "Custom prefix $PREFIX: skipping pacman."
fi
[ "$DRY_RUN" = 1 ] && SUDO=""

# --- fonts (open fonts, not stored in the repo) ----------------------------
FONTS_DIR="$SRC/dasma/fonts"
download_font() {
    # $1 = file name, $2 = url
    if [ -f "$FONTS_DIR/$1" ]; then return 0; fi
    say "Downloading font $1 ..."
    run curl -fsSL "$2" -o "$FONTS_DIR/$1" || say "Font $1 failed to download; system fonts will be used."
}
if [ "$DRY_RUN" = 0 ]; then mkdir -p "$FONTS_DIR"; fi
# Static weights, NOT the variable fonts: Qt registers only a variable
# font's default instance (Outfit Thin / Fredoka Light) and ignores the
# weight axis, which made every label render hairline-thin.
# Remove variable fonts left by older installs so they cannot shadow these.
if [ "$DRY_RUN" = 0 ]; then rm -f "$FONTS_DIR/Fredoka.ttf" "$FONTS_DIR/Outfit.ttf"; fi
download_font "Fredoka-Medium.ttf" \
    "https://fonts.gstatic.com/s/fredoka/v17/X7nP4b87HvSqjb_WIi2yDCRwoQ_k7367_B-i2yQag0-mac3OwyLMFg.ttf"
download_font "Fredoka-SemiBold.ttf" \
    "https://fonts.gstatic.com/s/fredoka/v17/X7nP4b87HvSqjb_WIi2yDCRwoQ_k7367_B-i2yQag0-mac3OLyXMFg.ttf"
download_font "Fredoka-Bold.ttf" \
    "https://fonts.gstatic.com/s/fredoka/v17/X7nP4b87HvSqjb_WIi2yDCRwoQ_k7367_B-i2yQag0-mac3OFiXMFg.ttf"
download_font "Outfit-Light.ttf" \
    "https://fonts.gstatic.com/s/outfit/v15/QGYyz_MVcBeNP4NjuGObqx1XmO1I4W61C4E.ttf"
download_font "Outfit-Regular.ttf" \
    "https://fonts.gstatic.com/s/outfit/v15/QGYyz_MVcBeNP4NjuGObqx1XmO1I4TC1C4E.ttf"
download_font "Outfit-Medium.ttf" \
    "https://fonts.gstatic.com/s/outfit/v15/QGYyz_MVcBeNP4NjuGObqx1XmO1I4QK1C4E.ttf"
download_font "Outfit-SemiBold.ttf" \
    "https://fonts.gstatic.com/s/outfit/v15/QGYyz_MVcBeNP4NjuGObqx1XmO1I4e6yC4E.ttf"
download_font "MaterialSymbolsRounded.ttf" \
    "https://github.com/google/material-design-icons/raw/master/variablefont/MaterialSymbolsRounded%5BFILL%2CGRAD%2Copsz%2Cwght%5D.ttf"

# --- native folder engine ---------------------------------------------------
if command -v g++ >/dev/null 2>&1 || command -v clang++ >/dev/null 2>&1; then
    say "Building the native folder engine..."
    run bash "$SRC/dasma/core/fscore/build.sh" build || say "Native engine build failed; the Python engine will be used."
else
    say "No C++ compiler found; the Python folder engine will be used."
fi

# --- install files ------------------------------------------------------------
say "Installing to $PREFIX ..."
run $SUDO mkdir -p "$PREFIX/lib/dasma" "$PREFIX/bin" \
    "$PREFIX/share/applications" \
    "$PREFIX/share/icons/hicolor/scalable/apps" \
    "$PREFIX/lib/systemd/user" \
    "$PREFIX/share/doc/dasma"
run $SUDO rm -rf "$PREFIX/lib/dasma/dasma"
run $SUDO cp -r "$SRC/dasma" "$PREFIX/lib/dasma/dasma"
run $SUDO find "$PREFIX/lib/dasma/dasma" -name __pycache__ -type d -prune -exec rm -rf {} +
run $SUDO install -m 755 "$SRC/packaging/dasma" "$PREFIX/bin/dasma"
run $SUDO install -m 755 "$SRC/packaging/dasma-tui" "$PREFIX/bin/dasma-tui"
run $SUDO install -m 644 "$SRC/packaging/dasma.desktop" "$PREFIX/share/applications/dasma.desktop"
run $SUDO install -m 644 "$SRC/packaging/dasma.svg" "$PREFIX/share/icons/hicolor/scalable/apps/dasma.svg"
run $SUDO install -m 644 "$SRC/packaging/dasma.service" "$PREFIX/lib/systemd/user/dasma.service"
run $SUDO install -m 644 "$SRC/README.md" "$SRC/LICENSE" "$PREFIX/share/doc/dasma/"

if [ "$DRY_RUN" = 1 ]; then
    say "Dry run only. Nothing was changed."
else
    say ""
    say "Dasma is installed. Run it with:  dasma"
    say "Terminal version:                 dasma-tui"
    say "Start in background on login:     systemctl --user enable dasma"
fi
