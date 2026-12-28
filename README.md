# Dasma

A fast, Material You file manager for Arch Linux.

<!-- Screenshot: add docs/screenshot.png and uncomment the line below.
![Dasma](docs/screenshot.png)
-->

## Install

One command (Arch Linux):

```sh
curl -fsSL https://raw.githubusercontent.com/BOSONwww/dasma/main/install.sh | sh
```

The installer checks your system, installs the dependencies with pacman,
builds the small native helper, downloads the open fonts, and installs
Dasma. Run it again any time to update.

Manual install from a clone:

```sh
git clone https://github.com/BOSONwww/dasma.git
cd dasma
./install.sh
```

Or build an Arch package:

```sh
makepkg -si
```

## Features

- Tabs, split view, and a places sidebar
- Quick Look previews (Space): images, PDF, text/code, audio, video, slides
- Fast search with filters, plus type-ahead in folders
- Archives open like folders (zip, tar, 7z, rar, and more)
- Built-in tools: batch rename, duplicate finder, image convert,
  checksums, disk usage, archive creation, split/join
- Material You design that follows your system colours
- A terminal version too: `dasma-tui`
- Background daemon for instant opening: `dasma --daemon`

## Requirements

Arch Linux (or an Arch-based distro) with:

- `python`, `python-pyqt6`, `qt6-svg`, `qt6-multimedia`
- Optional, for more previews and features: `qt6-wayland`, `poppler`,
  `ffmpeg`, `qpdf`, `7zip`, `unrar`, `libreoffice-fresh`

The installer installs these for you.

## Run from source

```sh
python -m dasma            # open your home folder
python -m dasma ~/Downloads
python -m dasma --tui      # terminal version, no Qt needed
```

## Notes

- Fonts (Fredoka, Outfit, Material Symbols Rounded) are open fonts and are
  downloaded by `install.sh` from Google's font repositories; they are not
  stored in this repo. Without them Dasma still works and falls back to
  system fonts and drawn icons.
- The folder engine (`fs_helper`) is a small C++17 program in
  `dasma/core/fscore/` and is compiled during install. Without it, a
  pure-Python engine is used.
- An optional native search library is not part of this repo; search uses
  the built-in Python engine, which is fast enough for normal folders.
- Dasma was previously developed under the name Impasto Files. On first
  run, your old settings are copied over automatically.

## License

MIT. See [LICENSE](LICENSE). Bundled font licenses are in `dasma/fonts/`.
