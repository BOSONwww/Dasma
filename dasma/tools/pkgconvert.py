"""The built-in tool: convert .deb / .rpm / .apk packages into Arch packages.

Contains: PkgConvert and its helpers (pkg_meta, arch_layout, merge_tree, ARCH_MAP).
Send this file for: that converter.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

from dasma.core.formatting import human_size
from dasma.core.system import spawn
from dasma.tools.base import Tool, bin_of, terminal_cmd
from dasma.widgets.controls import Check, Combo, edit


# ── .deb / .rpm / .apk → Arch package ───────────────────────────────────────
ARCH_MAP = {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "aarch64", "aarch64": "aarch64",
            "i386": "i686", "i686": "i686", "armhf": "armv7h", "armv7hl": "armv7h", "armv7l": "armv7h",
            "all": "any", "noarch": "any", "any": "any"}


def merge_tree(src: Path, dst: Path):
    """Move src into dst (merging folders; an existing file in dst wins)."""
    dst.mkdir(parents=True, exist_ok=True)
    for item in list(src.iterdir()):
        t = dst / item.name
        if item.is_dir() and not item.is_symlink():
            if t.is_dir() and not t.is_symlink():
                merge_tree(item, t)
            elif not os.path.lexists(t):
                shutil.move(str(item), str(t))
        elif not os.path.lexists(t):
            shutil.move(str(item), str(t))
    shutil.rmtree(src, ignore_errors=True)


def arch_layout(root: Path, log) -> None:
    """Debian / Fedora layouts → Arch layout (/bin /sbin /lib are symlinks to /usr here)."""
    for a, b in (("lib", "usr/lib"), ("lib64", "usr/lib"), ("usr/lib64", "usr/lib"), ("bin", "usr/bin"),
                 ("sbin", "usr/bin"), ("usr/sbin", "usr/bin")):
        d = root / a
        if d.is_dir() and not d.is_symlink():
            merge_tree(d, root / b)
            log(f"moved /{a} → /{b}")
    lib = root / "usr/lib"
    if lib.is_dir():
        for d in lib.glob("*-linux-gnu*"):                       # multiarch dirs
            if d.is_dir() and not d.is_symlink():
                merge_tree(d, lib)
                log(f"moved /usr/lib/{d.name}/* → /usr/lib")
    for junk in ("run", "var/run", "tmp", "dev", "proc", "sys"):
        j = root / junk
        if j.exists() and not j.is_symlink():
            shutil.rmtree(j, ignore_errors=True)


def pkg_meta(ctx, src: Path, ext: str, work: Path) -> dict:
    """name / version / arch / description / depends-as-text from the package itself."""
    m = {"name": "", "ver": "", "arch": "", "desc": "", "url": "", "deps": ""}
    if ext == "deb":
        ctrl = work / "control"
        ctrl.mkdir()
        cf = next(work.glob("control.tar*"), None)
        if cf:
            subprocess.run([bin_of("bsdtar"), "-xf", str(cf), "-C", str(ctrl)], capture_output=True, timeout=60)
        txt = next((p for p in ctrl.rglob("control") if p.is_file()), None)
        if txt:
            cur = ""
            for line in txt.read_text(errors="replace").splitlines():
                if line[:1] in (" ", "\t"):
                    continue
                k, _, v = line.partition(":")
                cur = k.strip().lower()
                v = v.strip()
                m[{"package": "name", "version": "ver", "architecture": "arch", "description": "desc",
                   "homepage": "url", "depends": "deps"}.get(cur, "_")] = v
            m.pop("_", None)
    elif ext == "rpm" and bin_of("rpm"):
        r = subprocess.run([bin_of("rpm"), "-qp", "--qf", "%{NAME}\\n%{VERSION}-%{RELEASE}\\n%{ARCH}\\n%{SUMMARY}\\n%{URL}\\n", str(src)],
                           capture_output=True, text=True, timeout=60)
        v = (r.stdout.splitlines() + [""] * 5)[:5]
        if r.returncode == 0:
            m.update(name=v[0], ver=v[1], arch=v[2], desc=v[3], url=v[4] if v[4] != "(none)" else "")
    elif ext == "apk":
        pi = work / ".PKGINFO"
        if pi.exists():
            for line in pi.read_text(errors="replace").splitlines():
                k, _, v = line.partition("=")
                k, v = k.strip(), v.strip()
                if k == "pkgname":
                    m["name"] = v
                elif k == "pkgver":
                    m["ver"] = v
                elif k == "arch":
                    m["arch"] = v
                elif k == "pkgdesc":
                    m["desc"] = v
                elif k == "url":
                    m["url"] = v
    if not m["name"] or not m["ver"]:                         # fall back to the file name
        st = src.stem
        g = (re.match(r"^(?P<n>.+?)[_-](?P<v>\d[^_]*)(?:[_-](?P<a>[A-Za-z0-9]+))?$", st)
             or re.match(r"^(?P<n>.+?)-(?P<v>\d.*?)\.(?P<a>[A-Za-z0-9_]+)$", st))
        if g:
            m["name"] = m["name"] or g.group("n")
            m["ver"] = m["ver"] or g.group("v")
            m["arch"] = m["arch"] or (g.group("a") or "")
        m["name"] = m["name"] or st
        m["ver"] = m["ver"] or "1.0"
    return m


class PkgConvert(Tool):
    title = "Install foreign package"
    desc = "Rebuild .deb / .rpm / .apk for Arch"
    category = "Convert"
    icon = "package"
    exts = {"deb", "rpm", "apk"}
    in_title = "Packages"
    drop_hint = "Drop .deb / .rpm / .apk files here, or use the buttons below"
    run_label = "Convert"
    out_text = "Save the Arch package next to the original file"
    needs = (("bsdtar",), ("makepkg",), ("fakeroot",))
    hint = "libarchive pacman fakeroot binutils"

    def build(self, f):
        self.after = f.row("When it is built", Combo(["Install it (a terminal opens for your password)",
                                                       "Only build the Arch package"]))
        self.deps = f.row("", Check("Detect missing libraries and add them as dependencies", True))
        self.name = f.row("Package name", edit("", "automatic"), "optional")

    def options(self):
        return {"install": self.after.currentIndex() == 0, "deps": self.deps.isChecked(),
                "name": re.sub(r"[^a-z0-9@._+-]", "", self.name.text().strip().lower())}

    # ---- helpers (worker thread) ----
    @staticmethod
    def _needed_libs(root: Path) -> set:
        readelf = bin_of("readelf")
        if not readelf:
            return set()
        need = set()
        n = 0
        for p in root.rglob("*"):
            if not p.is_file() or p.is_symlink():
                continue
            try:
                with open(p, "rb") as fh:
                    if fh.read(4) != b"\x7fELF":
                        continue
            except OSError:
                continue
            n += 1
            if n > 600:
                break
            r = subprocess.run([readelf, "-d", str(p)], capture_output=True, text=True, timeout=30)
            need.update(re.findall(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]", r.stdout))
        return need

    @staticmethod
    def _installed_libs(root: Path) -> set:
        have = {p.name for p in root.rglob("*.so*")}
        try:
            out = subprocess.run(["ldconfig", "-p"], capture_output=True, text=True, timeout=30).stdout
            have.update(re.findall(r"^\s*(\S+) \(", out, re.M))
        except Exception:  # noqa: BLE001
            pass
        return have

    def _find_deps(self, ctx, root: Path) -> list:
        missing = sorted(self._needed_libs(root) - self._installed_libs(root))
        if not missing:
            ctx.log("All required libraries are available.")
            return []
        ctx.log("Libraries not on this system: " + ", ".join(missing))
        if not bin_of("pacman"):
            return []
        deps = []
        for lib in missing:
            ctx.check()
            r = subprocess.run(["pacman", "-F", lib], capture_output=True, text=True, timeout=60)
            m = re.search(r"^[\w.-]+/([\w.+@-]+) ", r.stdout, re.M)
            if m:
                ctx.log(f"  {lib}  →  {m.group(1)}")
                if m.group(1) not in deps:
                    deps.append(m.group(1))
            else:
                ctx.log(f"  {lib}  →  no provider found (run  sudo pacman -Fy  and try again)")
        return deps

    def process(self, ctx, src, outdir, o):
        ext = src.suffix.lower().lstrip(".")
        dest_dir = self.folder(src, outdir)
        ctx.progress(-1)
        bsdtar = bin_of("bsdtar")
        with tempfile.TemporaryDirectory(prefix="dasma-pkg-") as td:
            work = Path(td) / "unpack"
            root = Path(td) / "build" / "root"
            work.mkdir()
            root.mkdir(parents=True)
            ctx.log("Unpacking …")
            ctx.run([bsdtar, "-xpf", str(src), "-C", str(work)], quiet=True)
            if ext == "deb":
                data = next(work.glob("data.tar*"), None)
                if not data:
                    raise RuntimeError("this .deb has no data archive")
                ctx.run([bsdtar, "-xpf", str(data), "-C", str(root)], quiet=True)
            else:
                for item in list(work.iterdir()):
                    if item.name.startswith(".") and ext == "apk":      # .PKGINFO, .SIGN…, .post-install
                        continue
                    shutil.move(str(item), str(root / item.name))
            meta = pkg_meta(ctx, src, ext, work)
            if not any(root.iterdir()):
                raise RuntimeError("the package contains no files")

            name = o["name"] or re.sub(r"[^a-z0-9@._+-]", "-", meta["name"].lower()).strip("-.") or "package"
            if not o["name"] and bin_of("pacman") and subprocess.run(["pacman", "-Si", name], capture_output=True).returncode == 0:
                ctx.log(f"“{name}” already exists in the Arch repositories — naming this one “{name}-repack”")
                name += "-repack"
            ver = meta["ver"]
            epoch = ""
            if re.match(r"^\d+:", ver):
                epoch, ver = ver.split(":", 1)
            ver = re.sub(r"[^A-Za-z0-9._+]", "_", ver.replace("~", ".")).strip("._") or "1"
            if not ver[0].isalnum():
                ver = "1" + ver
            arch = ARCH_MAP.get(meta["arch"].lower(), "x86_64")
            ctx.log(f"Package: {name} {ver} ({arch})")
            if meta["deps"]:
                ctx.log("Original dependencies (other distro, names differ): " + meta["deps"])

            arch_layout(root, ctx.log)
            deps = self._find_deps(ctx, root) if o["deps"] else []
            ctx.check()

            def q(s: str) -> str:
                return s.replace("'", "").replace("\n", " ").replace("\\", "")[:200]
            pkgbuild = (f"pkgname='{name}'\npkgver='{ver}'\npkgrel=1\n" + (f"epoch={epoch}\n" if epoch else "")
                        + f"pkgdesc='{q(meta['desc']) or 'Repackaged ' + src.name}'\narch=('{arch}')\n"
                        + (f"url='{q(meta['url'])}'\n" if meta["url"].startswith("http") else "")
                        + "license=('custom')\n"
                        + (("depends=(" + " ".join(f"'{d}'" for d in deps) + ")\n") if deps else "")
                        + "options=('!strip' '!debug' '!lto' 'emptydirs')\n"
                        + 'package() {\n  cp -a --no-preserve=ownership "$startdir/root/." "$pkgdir/"\n}\n')
            bdir = Path(td) / "build"
            (bdir / "PKGBUILD").write_text(pkgbuild)
            env = {"PKGDEST": str(dest_dir), "PKGEXT": ".pkg.tar.zst", "BUILDDIR": str(Path(td) / "mk")}
            lst = subprocess.run([bin_of("makepkg"), "--packagelist"], cwd=bdir, env={**os.environ, **env},
                                 capture_output=True, text=True, timeout=60)
            target = Path(lst.stdout.strip().splitlines()[-1]) if lst.stdout.strip() else None
            if target:
                ctx.partial.append(target)
            ctx.log("Building the Arch package …")
            ctx.run([bin_of("makepkg"), "-f", "--nodeps", "--nocheck", "--noconfirm", "--skipinteg"],
                    cwd=str(bdir), env=env)
            if not target or not target.exists():
                raise RuntimeError("makepkg finished but the package file was not found")
        ctx.log(f"Built {target.name}  ({human_size(target.stat().st_size)})")
        if o["install"]:
            cmd = terminal_cmd(f"sudo pacman -U {shlex.quote(str(target))}; echo; printf 'Press Enter to close… '; read _")
            if cmd and spawn(cmd):
                ctx.log("A terminal was opened — confirm the installation there.")
            else:
                ctx.log(f"No terminal found. Install it yourself:  sudo pacman -U {shlex.quote(str(target))}")
        return [target]
