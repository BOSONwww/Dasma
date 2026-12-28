"""The list of tools and loading of custom tools.

Contains: TOOLS / BUILTIN_TOOLS, tools_dir() (~/.config/dasma/tools), reload_custom_tools(),
install_tool_code(), and _exec_tool_code() — which runs a custom tool in a namespace holding every name of
the app (what the single-file version had), so existing custom tools keep working.
Send this file for: how custom tools are found / installed / executed.
"""
from __future__ import annotations

import os
import re
import sys
import types
from pathlib import Path

from dasma.config import APP_ID
from dasma.tools import qt_names
from dasma.tools.base import Tool
from dasma.tools.convert import CreateArchive, ImageConvert
from dasma.tools.inspect import Checksums, DiskUsage, DuplicateFinder, SplitJoin
from dasma.tools.pkgconvert import PkgConvert
from dasma.tools.rename import BatchRename


# grouped on the home page by Tool.category, in this order
BUILTIN_TOOLS = [BatchRename, DuplicateFinder,                       # Organize
                 ImageConvert, CreateArchive, SplitJoin, PkgConvert,  # Convert
                 Checksums, DiskUsage]                                # Check & verify
TOOLS = list(BUILTIN_TOOLS)


# ── user-made tools: written by an AI from a prompt this app builds ──────────
def tools_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / APP_ID / "tools"


def tool_namespace() -> dict:
    """Every module-level name the app had when it was a single file (tool code may use any of them)."""
    def own(k, v):      # skip dunders and the sub-module objects a package carries as attributes
        return not k.startswith("__") and not (isinstance(v, types.ModuleType) and v.__name__.startswith("dasma"))

    ns = {k: v for k, v in vars(qt_names).items() if own(k, v)}
    for name, mod in list(sys.modules.items()):
        if name.startswith("dasma.") and mod is not None:
            ns.update({k: v for k, v in vars(mod).items() if own(k, v)})
    return ns


def _exec_tool_code(code: str, label: str) -> list:
    """Run tool code in a namespace holding every name of the app and return the Tool classes it defines."""
    ns = tool_namespace()
    base = set(ns)
    ns["__name__"] = "dasma_tool"
    exec(compile(code, label, "exec"), ns)
    found = [v for k, v in ns.items() if k not in base and isinstance(v, type)
             and issubclass(v, Tool) and v is not Tool]
    for c in found:
        if not c.title:
            raise ValueError(f"{c.__name__} has no title")
        if c.process is Tool.process and c.process_all is Tool.process_all:
            raise ValueError(f"{c.__name__} does not define process()")
    return found


def reload_custom_tools() -> list:
    """(Re)load every *.py in the tools folder; returns [(file, error)] for the ones that failed."""
    TOOLS[:] = BUILTIN_TOOLS
    errors = []
    d = tools_dir()
    for f in sorted(d.glob("*.py")) if d.is_dir() else []:
        try:
            for c in _exec_tool_code(f.read_text(encoding="utf-8"), str(f)):
                c._file = f
                TOOLS.append(c)
        except Exception as e:  # noqa: BLE001
            errors.append((f.name, str(e)))
    return errors


def install_tool_code(code: str) -> str:
    """Validate pasted code, save it in the tools folder and reload. Returns the new tool's title."""
    m = re.search(r"```(?:python|py)?[ \t]*\n(.*?)```", code, re.S)
    code = (m.group(1) if m else code).strip() + "\n"
    if not code.strip():
        raise ValueError("nothing to add — paste the code first")
    found = _exec_tool_code(code, "<pasted tool>")
    if not found:
        raise ValueError("no class that inherits from Tool was found")
    name = re.sub(r"(?<!^)(?=[A-Z])", "_", found[0].__name__).lower()
    d = tools_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.py").write_text(code, encoding="utf-8")
    reload_custom_tools()
    return found[0].title
