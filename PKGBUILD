# Maintainer: BOSONwww
pkgname=dasma
pkgver=1.0.0
pkgrel=1
pkgdesc="Fast Material You file manager with tabs, split view, Quick Look and search"
arch=('x86_64')
url="https://github.com/BOSONwww/Dasma"
license=('MIT')
depends=('python' 'python-pyqt6' 'qt6-svg' 'qt6-multimedia')
optdepends=(
  'qt6-wayland: Wayland support'
  'poppler: PDF previews'
  'ffmpeg: video thumbnails and playback'
  'qpdf: PDF annotation saving'
  '7zip: 7z and other archives'
  'unrar: rar archives'
  'libreoffice-fresh: presentation previews'
)
makedepends=('git' 'gcc' 'curl')
source=("dasma::git+$url.git"
        "Fredoka.ttf::https://github.com/google/fonts/raw/main/ofl/fredoka/Fredoka%5Bwdth%2Cwght%5D.ttf"
        "Outfit.ttf::https://github.com/google/fonts/raw/main/ofl/outfit/Outfit%5Bwght%5D.ttf"
        "MaterialSymbolsRounded.ttf::https://github.com/google/material-design-icons/raw/master/variablefont/MaterialSymbolsRounded%5BFILL%2CGRAD%2Copsz%2Cwght%5D.ttf")
sha256sums=('SKIP' 'SKIP' 'SKIP' 'SKIP')

build() {
  cd "$srcdir/dasma"
  bash dasma/core/fscore/build.sh build
}

package() {
  cd "$srcdir/dasma"
  install -dm755 "$pkgdir/usr/lib/dasma"
  cp -r dasma "$pkgdir/usr/lib/dasma/dasma"
  find "$pkgdir/usr/lib/dasma/dasma" -name __pycache__ -type d -prune -exec rm -rf {} +
  install -Dm644 "$srcdir/Fredoka.ttf" "$pkgdir/usr/lib/dasma/dasma/fonts/Fredoka.ttf"
  install -Dm644 "$srcdir/Outfit.ttf" "$pkgdir/usr/lib/dasma/dasma/fonts/Outfit.ttf"
  install -Dm644 "$srcdir/MaterialSymbolsRounded.ttf" \
    "$pkgdir/usr/lib/dasma/dasma/fonts/MaterialSymbolsRounded.ttf"
  install -Dm755 packaging/dasma "$pkgdir/usr/bin/dasma"
  install -Dm755 packaging/dasma-tui "$pkgdir/usr/bin/dasma-tui"
  install -Dm644 packaging/dasma.desktop "$pkgdir/usr/share/applications/dasma.desktop"
  install -Dm644 packaging/dasma.svg "$pkgdir/usr/share/icons/hicolor/scalable/apps/dasma.svg"
  install -Dm644 packaging/dasma.service "$pkgdir/usr/lib/systemd/user/dasma.service"
  install -Dm644 README.md LICENSE -t "$pkgdir/usr/share/doc/dasma/"
}
