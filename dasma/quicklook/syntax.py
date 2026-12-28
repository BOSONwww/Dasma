"""Syntax colouring for the text Quick Look page (no outside library needed).

Contains: language_for() (file name → language), LANGUAGES (names for the menu), Highlighter (QSyntaxHighlighter),
palette() / palette_from_roles() (token colours derived from the Material theme roles, so code matches the
desktop palette in brown / dark / light / matugen instead of a fixed foreign scheme).
Send this file for: a language that is coloured wrongly, a new language, the colours.
"""
from __future__ import annotations

import os
import re

from PyQt6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat

_C_KW = ("auto break case const continue default do else enum extern for goto if inline register return sizeof "
         "static struct switch typedef union volatile while").split()
_CPP_KW = _C_KW + ("alignas class constexpr delete explicit export final friend mutable namespace new noexcept "
                   "operator override private protected public template this throw try catch typename using "
                   "virtual").split()
_C_TYPES = ("int long short char float double void unsigned signed bool size_t uint8_t uint16_t uint32_t uint64_t "
            "int8_t int16_t int32_t int64_t string").split()
_JS_KW = ("async await break case catch class const continue debugger default delete do else export extends "
          "finally for from function if import in instanceof let new of return static super switch this throw try "
          "typeof var void while with yield interface type enum implements namespace declare readonly public "
          "private protected abstract as").split()

# name → settings.  kw: keywords · bi: builtins / types · const: constants · lc: line comments · bc: block comment
# q: quote characters · tq: triple-quoted strings · mlq: a quote that may span lines (template / raw strings)
# extra: [(regex, kind)] tried first, in order
LANGUAGES: dict[str, dict] = {
    "Python": dict(kw="and as assert async await break class continue def del elif else except finally for from "
                      "global if import in is lambda nonlocal not or pass raise return try while with yield match case",
                   bi="print len range int str float list dict set tuple bool bytes open super self cls isinstance "
                      "enumerate zip map filter sorted sum min max abs any all type object Exception ValueError "
                      "TypeError KeyError OSError Path", const="True False None",
                   lc=["#"], q="\"'", tq=True,
                   extra=[(r"@[A-Za-z_][\w.]*", "deco"),
                          (r"\b[rfbuRFBU]{1,2}(?=[\"'])", "deco")]),
    "JavaScript": dict(kw=" ".join(_JS_KW), bi="console window document Math JSON Object Array String Number Promise "
                       "Map Set Error require module exports process", const="true false null undefined NaN Infinity",
                       lc=["//"], bc=("/*", "*/"), q="\"'", mlq="`",
                       extra=[(r"@[A-Za-z_]\w*", "deco")]),
    "TypeScript": dict(kw=" ".join(_JS_KW), bi="string number boolean any unknown never void object Record Partial "
                       "Promise Array Map Set console window document", const="true false null undefined",
                       lc=["//"], bc=("/*", "*/"), q="\"'", mlq="`", extra=[(r"@[A-Za-z_]\w*", "deco")]),
    "C": dict(kw=" ".join(_C_KW), bi=" ".join(_C_TYPES), const="NULL true false", lc=["//"], bc=("/*", "*/"),
              q="\"'", extra=[(r"^\s*#\s*\w+", "deco")]),
    "C++": dict(kw=" ".join(_CPP_KW), bi=" ".join(_C_TYPES) + " std vector map set unique_ptr shared_ptr auto",
                const="nullptr NULL true false", lc=["//"], bc=("/*", "*/"), q="\"'",
                extra=[(r"^\s*#\s*\w+", "deco"), (r"\b[A-Za-z_]\w*(?=::)", "type")]),
    "C#": dict(kw=" ".join(_CPP_KW) + " var async await namespace using get set readonly sealed partial foreach in "
               "is as out ref params", bi=" ".join(_C_TYPES) + " String List Dictionary Task",
               const="null true false", lc=["//"], bc=("/*", "*/"), q="\"'"),
    "Java": dict(kw="abstract assert break case catch class const continue default do else enum extends final finally "
                    "for if implements import instanceof interface native new package private protected public return "
                    "static super switch synchronized this throw throws try void volatile while var record",
                 bi="int long short byte char float double boolean String Integer List Map Set Object System",
                 const="null true false", lc=["//"], bc=("/*", "*/"), q="\"'", extra=[(r"@[A-Za-z_]\w*", "deco")]),
    "Kotlin": dict(kw="as break class continue do else for fun if in interface is object package return super this "
                      "throw try typealias val var when while by catch finally import override open data sealed "
                      "private public protected internal suspend", bi="Int Long String Boolean List Map Set Any Unit",
                   const="null true false", lc=["//"], bc=("/*", "*/"), q="\"'"),
    "Go": dict(kw="break case chan const continue default defer else fallthrough for func go goto if import "
                  "interface map package range return select struct switch type var",
               bi="int int8 int16 int32 int64 uint uint8 uint16 uint32 uint64 float32 float64 string bool byte rune "
                  "error any make new len cap append copy panic recover fmt", const="true false nil iota",
               lc=["//"], bc=("/*", "*/"), q="\"'", mlq="`"),
    "Rust": dict(kw="as async await break const continue crate dyn else enum extern fn for if impl in let loop match "
                    "mod move mut pub ref return self Self static struct super trait type unsafe use where while",
                 bi="i8 i16 i32 i64 i128 isize u8 u16 u32 u64 u128 usize f32 f64 bool char str String Vec Option "
                    "Result Box Rc Arc println format vec", const="true false None Some Ok Err",
                 lc=["//"], bc=("/*", "*/"), q="\"",
                 extra=[(r"#!?\[[^\]]*\]", "deco"), (r"\b[A-Za-z_]\w*!", "func"),
                        (r"'[a-z_]\w*\b", "deco"), (r"\b[A-Za-z_]\w*(?=::)", "type")]),
    "Swift": dict(kw="associatedtype class deinit enum extension fileprivate func import init inout internal let "
                     "open operator private protocol public static struct subscript typealias var break case continue "
                     "default defer do else fallthrough for guard if in repeat return switch where while as catch "
                     "is throw throws try self super", bi="Int String Double Float Bool Array Dictionary Set Any",
                  const="nil true false", lc=["//"], bc=("/*", "*/"), q="\""),
    "PHP": dict(kw="abstract and as break case catch class clone const continue declare default do echo else elseif "
                   "enddeclare endfor endforeach endif endswitch endwhile extends final finally fn for foreach "
                   "function global if implements include include_once instanceof interface namespace new or print "
                   "private protected public require require_once return static switch throw trait try use var "
                   "while yield", bi="array string int float bool isset empty count strlen die exit",
                const="true false null TRUE FALSE NULL", lc=["//", "#"], bc=("/*", "*/"), q="\"'",
                extra=[(r"\$[A-Za-z_]\w*", "bi"), (r"<\?php|\?>", "deco")]),
    "Ruby": dict(kw="BEGIN END alias and begin break case class def defined? do else elsif end ensure for if in "
                    "module next not or redo rescue retry return self super then undef unless until when while yield "
                    "require include attr_accessor attr_reader", bi="puts print p lambda proc",
                 const="true false nil", lc=["#"], q="\"'", extra=[(r":[A-Za-z_]\w*", "bi"), (r"@@?[A-Za-z_]\w*", "bi")]),
    "Lua": dict(kw="and break do else elseif end for function goto if in local not or repeat return then until while",
                bi="print pairs ipairs require table string math os io tostring tonumber type setmetatable",
                const="true false nil", lc=["--"], q="\"'"),
    "Perl": dict(kw="my our local sub if elsif else unless while until for foreach return last next redo use "
                    "package require and or not eq ne lt gt le ge", bi="print say push pop shift unshift keys values",
                 const="", lc=["#"], q="\"'", extra=[(r"[$@%][A-Za-z_]\w*", "bi")]),
    "Shell": dict(kw="if then else elif fi for while until do done case esac in function select return exit break "
                     "continue local export readonly declare unset source alias", bi="echo printf cd ls cat grep sed awk "
                     "find sudo pacman systemctl mkdir rm cp mv chmod chown set test read eval exec trap",
                  const="true false", lc=["#"], q="\"'`",
                  extra=[(r"\$\{[^}]*\}|\$[A-Za-z_]\w*|\$[0-9#?@*!$]", "deco"),
                         (r"(?<=\s)--[A-Za-z][\w-]*", "property")]),
    "SQL": dict(kw="select from where insert into values update set delete create table alter drop index view join "
                   "inner left right outer full on group by order having limit offset union all distinct as and or not "
                   "null is in like between exists case when then else end primary key foreign references default "
                   "unique constraint begin commit rollback with", bi="count sum avg min max coalesce cast int integer "
                   "varchar text boolean date timestamp serial", const="true false", lc=["--"], bc=("/*", "*/"),
                q="\"'", ci=True),
    "QML": dict(kw="import as property signal function var let const if else for while return on id readonly alias "
                   "required component", bi="Item Rectangle Text Image MouseArea Column Row Grid Window Button "
                   "ListView Repeater Timer Component Loader", const="true false null undefined parent",
                lc=["//"], bc=("/*", "*/"), q="\"'"),
    "CSS": dict(kw="", bi="", const="", bc=("/*", "*/"), q="\"'",
                extra=[(r"--[\w-]+", "property"), (r"@[\w-]+", "deco"),
                       (r"[.#][A-Za-z_][\w-]*(?=[^{;}]*\{)", "type"),
                       (r"::?[a-z-]+(?=[\s{,])", "deco"),
                       (r"[a-z-]+(?=\s*:(?!:))", "key"), (r"#[0-9a-fA-F]{3,8}\b", "number"),
                       (r"\b\d+(?:\.\d+)?(?:px|em|rem|%|vh|vw|s|ms|deg|fr|ch)?\b", "number")]),
    "HTML": dict(kw="", bi="", const="", bc=("<!--", "-->"), q="\"'",
                 extra=[(r"<!DOCTYPE[^>]*>", "deco"), (r"</?[A-Za-z][\w:-]*", "tag"), (r"/?>", "tag"),
                        (r"[A-Za-z_:][\w:.-]*(?=\s*=)", "key"), (r"&[\w#]+;", "number")]),
    "XML": dict(kw="", bi="", const="", bc=("<!--", "-->"), q="\"'",
                extra=[(r"</?[A-Za-z_?][\w:.-]*", "tag"), (r"\??/?>", "tag"), (r"[A-Za-z_:][\w:.-]*(?=\s*=)", "key")]),
    "JSON": dict(kw="", bi="", const="true false null", q="\"",
                 extra=[(r'"(?:\\.|[^"\\])*"(?=\s*:)', "key")]),
    "YAML": dict(kw="", bi="", const="true false null yes no on off", lc=["#"], q="\"'",
                 extra=[(r"^\s*-?\s*[\w.\-/ ]+(?=:(?:\s|$))", "key"), (r"[&*][\w-]+", "deco"),
                        (r"!![\w-]+", "deco"), (r"^---|^\.\.\.", "deco")]),
    "TOML / INI": dict(kw="", bi="", const="true false", lc=["#", ";"], q="\"'",
                       extra=[(r"^\s*\[[^\]]*\]", "type"), (r"^\s*[\w.\-]+(?=\s*=)", "key")]),
    "Desktop / Config": dict(kw="", bi="", const="true false", lc=["#"], q="\"'",
                             extra=[(r"^\s*\[[^\]]*\]", "type"), (r"^\s*[\w.\-\[\]@]+(?=\s*[=:])", "key")]),
    "Makefile": dict(kw="ifeq ifneq ifdef ifndef else endif include define endef export override", bi="",
                     const="", lc=["#"], q="\"'",
                     extra=[(r"^[\w./%-]+(?=\s*:(?!=))", "func"), (r"\$[({][^)}]*[)}]|\$[@<^?*]", "deco"),
                            (r"^\s*[A-Z_a-z]\w*(?=\s*[:+?]?=)", "key")]),
    "Dockerfile": dict(kw="FROM RUN CMD LABEL EXPOSE ENV ADD COPY ENTRYPOINT VOLUME USER WORKDIR ARG ONBUILD "
                          "STOPSIGNAL HEALTHCHECK SHELL AS", bi="", const="", lc=["#"], q="\"'"),
    "PKGBUILD": dict(kw="if then else elif fi for while do done case esac in function return exit local", bi="install "
                     "cd make mkdir cp rm sed echo printf", const="true false", lc=["#"], q="\"'`",
                     extra=[(r"\$\{[^}]*\}|\$[A-Za-z_]\w*", "deco"),
                            (r"^(?:pkgname|pkgver|pkgrel|pkgdesc|arch|url|license|depends|makedepends|optdepends|"
                             r"source|sha256sums|md5sums|provides|conflicts|backup|options|install|b2sums)(?==)", "key")]),
    "Markdown": dict(kw="", bi="", const="", q="",
                     extra=[(r"^\s*#{1,6}\s.*", "heading"), (r"^\s*(?:```|~~~).*$", "comment"),
                            (r"`[^`\n]+`", "string"), (r"\*\*[^*\n]+\*\*|__[^_\n]+__", "type"),
                            (r"~~[^~\n]+~~", "comment"), (r"\[[^\]\n]*\]\([^)\n]*\)", "func"),
                            (r"^\s*(?:[-*+]|\d+\.)\s+(?:\[[ xX]\]\s+)?", "deco"),
                            (r"^\s*>.*", "comment"), (r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$", "deco"),
                            (r"^\s*\|.*\|\s*$", "property")]),
    "Diff": dict(kw="", bi="", const="", q="",
                 extra=[(r"^\+\+\+.*|^---.*|^diff .*|^index .*", "type"), (r"^@@.*", "deco"), (r"^\+.*", "add"),
                        (r"^-.*", "del")]),
    "Dart": dict(kw="abstract as assert async await break case catch class const continue covariant default deferred "
                    "do dynamic else enum export extends extension external factory final finally for Function get "
                    "hide if implements import in interface is late library mixin new null of on operator part "
                    "required rethrow return set show static super switch sync this throw try type typedef var void "
                    "while with yield", bi="int double num bool String List Map Set Future Stream print",
                 const="true false null", lc=["//"], bc=("/*", "*/"), q="\"'"),
    "Haskell": dict(kw="as case class data default deriving do else foreign hiding if import in infix infixl infixr "
                       "instance let module newtype of qualified then type where", bi="Int Integer Double Float Bool "
                       "Char String IO Maybe Either print putStrLn map filter foldr",
                    const="True False Nothing Just", lc=["--"], bc=("{-", "-}"), q="\"'"),
    "Elixir": dict(kw="defmodule def defp defmacro do end if else unless case cond when and or not in alias import "
                      "require use fn receive try catch rescue after", bi="IO Enum Map List String Kernel",
                   const="true false nil", lc=["#"], q="\"",
                   extra=[(r":[A-Za-z_]\w*[?!]?", "bi"), (r"@[A-Za-z_]\w*", "deco")]),
    "Scala": dict(kw="abstract case catch class def do else extends false final finally for forSome if implicit "
                     "import lazy match new null object override package private protected return sealed super this "
                     "throw trait try true type val var while with yield given enum export extension inline opaque "
                     "open transparent using", bi="Int Long Double Float Boolean String List Map Set Option Some None "
                     "println", const="true false null", lc=["//"], bc=("/*", "*/"), q="\"'"),
    "R": dict(kw="if else repeat while function for in next break TRUE FALSE NULL Inf NaN NA library require",
              bi="c list data.frame matrix print summary plot length nrow ncol",
              const="TRUE FALSE NULL", lc=["#"], q="\"'"),
    "Julia": dict(kw="baremodule begin break catch const continue do else elseif end export false finally for function "
                     "global if import let local macro module quote return struct true try using while mutable "
                     "primitive type where", bi="Int Float64 String Bool Vector Dict println push",
                  const="true false nothing missing", lc=["#"], bc=("#=", "=#"), q="\""),
    "Nix": dict(kw="assert else if in inherit let or rec then with", bi="builtins import derivation pkgs lib",
                const="true false null", lc=["#"], bc=("/*", "*/"), q="\"",
                extra=[(r"^\s*[\w.\-]+(?=\s*=)", "key")]),
    "Vim script": dict(kw="set let if else elseif endif for endfor while endwhile function endfunction return call "
                          "echo execute augroup autocmd map nmap imap vmap nnoremap inoremap vnoremap",
                       bi="", const="", lc=['"'], q="'",
                       extra=[(r"^\s*:[a-z]+", "deco")]),
    "GraphQL": dict(kw="type input enum interface union scalar schema query mutation subscription fragment on "
                       "extend directive implements", bi="String Int Float Boolean ID",
                    const="true false null", lc=["#"], q="\"",
                    extra=[(r"@[A-Za-z_]\w*", "deco"), (r"\$[A-Za-z_]\w*", "bi")]),
    "Protobuf": dict(kw="syntax package import option message enum service rpc returns stream reserved extensions "
                        "repeated optional required oneof map", bi="double float int32 int64 uint32 uint64 sint32 "
                        "sint64 fixed32 fixed64 sfixed32 sfixed64 bool string bytes",
                     const="true false", lc=["//"], bc=("/*", "*/"), q="\"'"),
    "Zig": dict(kw="addrspace align allowzero and anyframe anytype asm async await break callconv catch comptime "
                   "const continue defer else enum errdefer error export extern false fn for if inline linksection "
                   "noalias noinline nosuspend null opaque or orelse packed pub resume return struct suspend switch "
                   "test threadlocal true try type undefined union unreachable usingnamespace var volatile while",
                bi="void bool u8 u16 u32 u64 usize i8 i16 i32 i64 isize f32 f64",
                const="true false null undefined", lc=["//"], q="\"",
                extra=[(r"@[A-Za-z_]\w*", "deco")]),
    "Log": dict(kw="", bi="", const="", q="",
                extra=[(r"\b(?:ERROR|FATAL|CRITICAL|FAIL(?:ED)?)\b.*", "del"),
                       (r"\b(?:WARN(?:ING)?)\b.*", "number"),
                       (r"\b(?:INFO|DEBUG|TRACE)\b", "deco"),
                       (r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b", "comment"),
                       (r"\b\d{2}:\d{2}:\d{2}\b", "comment")]),
    "Plain text": dict(kw="", bi="", const="", q=""),
}

_EXT = {
    ".py": "Python", ".pyw": "Python", ".pyi": "Python", ".js": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".jsx": "JavaScript", ".ts": "TypeScript", ".tsx": "TypeScript", ".c": "C", ".h": "C", ".cpp": "C++",
    ".cc": "C++", ".cxx": "C++", ".hpp": "C++", ".hh": "C++", ".cs": "C#", ".java": "Java", ".kt": "Kotlin",
    ".kts": "Kotlin", ".go": "Go", ".rs": "Rust", ".swift": "Swift", ".php": "PHP", ".rb": "Ruby", ".lua": "Lua",
    ".pl": "Perl", ".pm": "Perl", ".sh": "Shell", ".bash": "Shell", ".zsh": "Shell", ".fish": "Shell", ".sql": "SQL",
    ".qml": "QML", ".css": "CSS", ".scss": "CSS", ".less": "CSS", ".html": "HTML", ".htm": "HTML", ".svg": "XML",
    ".xml": "XML", ".xsl": "XML", ".ui": "XML", ".json": "JSON", ".jsonc": "JSON", ".yml": "YAML", ".yaml": "YAML",
    ".toml": "TOML / INI", ".ini": "TOML / INI", ".cfg": "TOML / INI", ".conf": "Desktop / Config",
    ".desktop": "Desktop / Config", ".service": "Desktop / Config", ".mk": "Makefile", ".md": "Markdown",
    ".markdown": "Markdown", ".diff": "Diff", ".patch": "Diff",
    ".dart": "Dart", ".hs": "Haskell", ".ex": "Elixir", ".exs": "Elixir", ".scala": "Scala", ".sc": "Scala",
    ".r": "R", ".jl": "Julia", ".nix": "Nix", ".vim": "Vim script", ".graphql": "GraphQL", ".gql": "GraphQL",
    ".proto": "Protobuf", ".zig": "Zig", ".log": "Log", ".vue": "HTML", ".svelte": "HTML",
    ".env": "Desktop / Config", ".gitignore": "Desktop / Config", ".txt": "Plain text",
}
_NAMES = {"makefile": "Makefile", "gnumakefile": "Makefile", "dockerfile": "Dockerfile", "pkgbuild": "PKGBUILD",
          ".bashrc": "Shell", ".zshrc": "Shell", ".profile": "Shell", ".bash_profile": "Shell",
          ".gitconfig": "TOML / INI", "cmakelists.txt": "Makefile", ".vimrc": "Vim script",
          ".env": "Desktop / Config", ".gitignore": "Desktop / Config", "cargo.toml": "TOML / INI",
          "cargo.lock": "TOML / INI", "pyproject.toml": "TOML / INI", "package.json": "JSON"}
_SHEBANG = (("python", "Python"), ("node", "JavaScript"), ("deno", "TypeScript"), ("bash", "Shell"), ("sh", "Shell"),
            ("zsh", "Shell"), ("fish", "Shell"), ("perl", "Perl"), ("ruby", "Ruby"), ("lua", "Lua"),
            ("php", "PHP"), ("julia", "Julia"), ("Rscript", "R"))

# Which languages use which line-comment token (comment toggle in the editor).
COMMENT_TOKEN = {name: (spec["lc"][0] if spec.get("lc") else "") for name, spec in LANGUAGES.items()}


def language_for(path: str, first_line: str = "") -> str:
    base = os.path.basename(path).lower()
    if base in _NAMES:
        return _NAMES[base]
    ext = os.path.splitext(base)[1]
    if ext in _EXT:
        return _EXT[ext]
    if first_line.startswith("#!"):
        for key, lang in _SHEBANG:
            if key in first_line:
                return lang
    return "Plain text"


# ── colours: derived from the Material roles, never a foreign fixed scheme ──
def _lum(c: QColor) -> float:
    def f(v: float) -> float:
        v /= 255.0
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    return 0.2126 * f(c.red()) + 0.7152 * f(c.green()) + 0.0722 * f(c.blue())


def _contrast(a: QColor, b: QColor) -> float:
    la, lb = _lum(a), _lum(b)
    if la < lb:
        la, lb = lb, la
    return (la + 0.05) / (lb + 0.05)


def _tone(base: QColor, hue_shift: float, dark: bool, bg: QColor, sat: float, light: float,
          minimum: float = 4.0) -> QColor:
    """`base`'s hue (rotated), re-toned for code on `bg`, stepped until legible."""
    h, _s, _l, _a = base.getHslF()
    if h < 0:                                   # achromatic role (grey secondary): borrow a warm/cool tint
        h = 0.08 if dark else 0.62
    h = (h + hue_shift) % 1.0
    c = QColor.fromHslF(h, sat, light)
    for _ in range(24):
        if _contrast(c, bg) >= minimum:
            break
        light = light + 0.025 if dark else light - 0.025
        if not 0.05 < light < 0.97:
            break
        c = QColor.fromHslF(h, sat, max(0.05, min(0.97, light)))
    return c


def palette_from_roles(roles: dict, dark: bool) -> dict[str, tuple[str, bool, bool]]:
    """kind → (colour, bold, italic), hues taken from primary / tertiary / secondary / error.

    Rotations keep the family resemblance of the desktop palette (a brown
    desktop gets warm code, a purple one gets violet code) while the roles
    stay far enough apart to tell keywords from strings from numbers."""
    def role(*names: str, fallback: str = "#888888") -> QColor:
        for n in names:
            v = roles.get(n)
            if v is not None:
                return QColor(v)
        return QColor(fallback)

    pri = role("primary", "accent")
    ter = role("tertiary", fallback=pri.name())
    sec = role("secondary", "fg_dim", fallback=pri.name())
    err = role("error", fallback="#e06c75")
    bg = role("surface_container_low", "panel", "surface", "frame",
              fallback="#1c1c1c" if dark else "#ffffff")
    dark = bg.lightness() < 140          # trust the actual surface, not the caller's guess
    fg_dim = role("on_surface_variant", "fg_dim", fallback="#999999")
    # Role-first hues: keyword = primary, func/string = tertiary family,
    # number/key = error family, property/builtin = secondary family.
    # Small rotations + lightness steps separate neighbours without ever
    # leaving the desktop palette's family.
    if dark:
        kw = _tone(pri, 0.0, dark, bg, 0.78, 0.74)
        fn = _tone(ter, 0.07, dark, bg, 0.68, 0.76)
        st = _tone(ter, -0.03, dark, bg, 0.58, 0.72)
        num = _tone(err, -0.07, dark, bg, 0.75, 0.75)
        typ = _tone(pri, -0.07, dark, bg, 0.62, 0.80)
        bi = _tone(sec, 0.05, dark, bg, 0.52, 0.78)
        key = _tone(err, 0.02, dark, bg, 0.72, 0.78)
        prop = _tone(sec, 0.0, dark, bg, 0.36, 0.82)
        deco = _tone(pri, 0.11, dark, bg, 0.72, 0.78)
    else:
        kw = _tone(pri, 0.0, dark, bg, 0.66, 0.37)
        fn = _tone(ter, 0.07, dark, bg, 0.62, 0.35)
        st = _tone(ter, -0.03, dark, bg, 0.56, 0.33)
        num = _tone(err, -0.07, dark, bg, 0.72, 0.40)
        typ = _tone(pri, -0.07, dark, bg, 0.62, 0.34)
        bi = _tone(sec, 0.05, dark, bg, 0.45, 0.37)
        key = _tone(err, 0.02, dark, bg, 0.70, 0.40)
        prop = _tone(sec, 0.0, dark, bg, 0.34, 0.38)
        deco = _tone(pri, 0.11, dark, bg, 0.68, 0.37)
    comment = QColor(int(fg_dim.red() + (bg.red() - fg_dim.red()) * 0.38),
                     int(fg_dim.green() + (bg.green() - fg_dim.green()) * 0.38),
                     int(fg_dim.blue() + (bg.blue() - fg_dim.blue()) * 0.38))
    if _contrast(comment, bg) < 3.0:                        # comments quiet, never invisible
        comment = _tone(fg_dim, 0.0, dark, bg, 0.18, 0.68 if dark else 0.42, minimum=3.0)
    add = _tone(ter, 0.0, dark, bg, 0.55, 0.76 if dark else 0.34)
    dele = _tone(err, 0.0, dark, bg, 0.65, 0.78 if dark else 0.40)
    return {
        "keyword": (kw.name(), True, False), "bi": (bi.name(), False, False),
        "string": (st.name(), False, False), "number": (num.name(), False, False),
        "comment": (comment.name(), False, True), "func": (fn.name(), False, False),
        "type": (typ.name(), True, False), "deco": (deco.name(), False, False),
        "key": (key.name(), False, False), "tag": (key.name(), True, False),
        "const": (num.name(), True, False), "add": (add.name(), False, False),
        "del": (dele.name(), False, False), "property": (prop.name(), False, False),
        "heading": (fn.name(), True, False), "todo": (dele.name(), True, False),
        "url": (fn.name(), False, False), "escape": (deco.name(), True, False),
    }


def palette(dark: bool) -> dict[str, tuple[str, bool, bool]]:
    """Fallback when no theme roles are handed in (fixed expressive-ish hues)."""
    roles = ({"primary": "#d3b8ff", "tertiary": "#ffb59d", "secondary": "#c9c2dc", "error": "#ffb4ab",
              "surface_container_low": "#2b1d3f", "on_surface_variant": "#cdb9e6"} if dark else
             {"primary": "#6d3bbf", "tertiary": "#a03d1f", "secondary": "#635b70", "error": "#ba1a1a",
              "surface_container_low": "#fff8ff", "on_surface_variant": "#6b5580"})
    return palette_from_roles(roles, dark)


_TODO = re.compile(r"\b(?:TODO|FIXME|XXX|HACK|NOTE|BUG)\b:?", re.IGNORECASE)
_URL = re.compile(r"https?://[^\s\"'<>)\]]+")
_ESCAPE = re.compile(r"\\(?:[nrtbfv0\\'\"`]|x[0-9a-fA-F]{2}|u\{?[0-9a-fA-F]{4,6}\}?|.)")
_INTERP = re.compile(r"\$\{[^}]*\}|\{[^{}]*\}")


class Highlighter(QSyntaxHighlighter):
    """Colours one block (line) at a time; the block state remembers an open /* comment,
    ''' string or `template` (states 1/2/3/4)."""

    def __init__(self, doc, lang: str = "Plain text", dark: bool = True, roles: dict | None = None):
        super().__init__(doc)
        self.lang, self.dark, self.roles = "", dark, roles
        self.fmt: dict[str, QTextCharFormat] = {}
        self.set_language(lang, dark, roles, rehighlight=False)

    def set_language(self, lang: str, dark: bool | None = None, roles: dict | None = None,
                     rehighlight: bool = True):
        if dark is not None:
            self.dark = dark
        if roles is not None:
            self.roles = roles
        self.lang = lang if lang in LANGUAGES else "Plain text"
        spec = LANGUAGES[self.lang]
        pal = palette_from_roles(self.roles, self.dark) if self.roles else palette(self.dark)
        self.fmt = {}
        for kind, (colour, bold, italic) in pal.items():
            f = QTextCharFormat()
            f.setForeground(QColor(colour))
            if bold:
                f.setFontWeight(QFont.Weight.DemiBold)
            f.setFontItalic(italic)
            if kind == "url":
                f.setFontUnderline(True)
            self.fmt[kind] = f
        self.ci = bool(spec.get("ci"))
        norm = (lambda w: w.lower()) if self.ci else (lambda w: w)
        self.kw = {norm(w) for w in spec.get("kw", "").split()}
        self.bi = {norm(w) for w in spec.get("bi", "").split()}
        self.const = {norm(w) for w in spec.get("const", "").split()}
        self.norm = norm
        self.bc = spec.get("bc")
        self.tq = bool(spec.get("tq"))
        self.mlq = spec.get("mlq", "")
        parts: list[str] = []                                           # one alternation; first group that fits wins
        self.kinds: list[str] = []
        flags = re.IGNORECASE if self.ci else 0

        def add(rx: str, kind: str):
            parts.append(f"(?P<g{len(parts)}>{rx})")
            self.kinds.append(kind)
        for rx, kind in spec.get("extra", []):
            add(rx, kind)
        for lc in spec.get("lc", []):
            add(re.escape(lc) + r".*", "comment")
        if self.bc:
            add(re.escape(self.bc[0]), "bc_open")
        if self.tq:
            add(r"'''|\"\"\"", "tq_open")
        if self.mlq:
            add(re.escape(self.mlq), "mlq_open")
        q = spec.get("q", "")
        if q:
            body = "|".join(f"{re.escape(c)}(?:\\\\.|[^{re.escape(c)}\\\\])*{re.escape(c)}?" for c in q)
            add(body, "string")
        if self.lang not in ("Markdown", "Diff", "Plain text", "Log"):
            add(r"\b(?:0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|"
                r"\d[\d_]*(?:\.\d[\d_]*)?(?:[eE][+-]?\d+)?[fFuUlL]*)\b", "number")
            add(r"[A-Za-z_][A-Za-z0-9_]*[?!]?", "word")
        self.rx = re.compile("|".join(parts), flags | re.MULTILINE) if parts else None
        if rehighlight:
            self.rehighlight()

    def _close(self, text: str, pos: int, end: str) -> int:
        i = text.find(end, pos)
        return -1 if i < 0 else i + len(end)

    def _kind_of(self, m: re.Match) -> str:
        name = m.lastgroup
        if name and name.startswith("g"):
            return self.kinds[int(name[1:])]
        for i, v in enumerate(m.groupdict().values()):   # an inner group matched last: find the outer one
            if v is not None:
                return self.kinds[i]
        return "word"

    def _decorate(self, text: str, s: int, e: int, kind: str):
        """Second pass inside a token: TODO/FIXME + URLs in comments, escapes and
        ${…}/{…} interpolation inside strings."""
        seg = text[s:e]
        if kind == "comment":
            for m in _TODO.finditer(seg):
                self.setFormat(s + m.start(), m.end() - m.start(), self.fmt["todo"])
            for m in _URL.finditer(seg):
                self.setFormat(s + m.start(), m.end() - m.start(), self.fmt["url"])
        elif kind == "string":
            for m in _ESCAPE.finditer(seg):
                self.setFormat(s + m.start(), m.end() - m.start(), self.fmt["escape"])
            if "{" in seg:
                for m in _INTERP.finditer(seg):
                    if m.end() - m.start() > 2:
                        self.setFormat(s + m.start(), m.end() - m.start(), self.fmt["escape"])

    def highlightBlock(self, text: str):
        state = self.previousBlockState()
        pos = 0
        n = len(text)
        self.setCurrentBlockState(0)
        if state in (1, 2, 3, 4):                                       # inside /* … */, ''' … ''', `…`
            end = {1: self.bc[1] if self.bc else "", 2: "'''", 3: '"""', 4: self.mlq}[state]
            kind = "comment" if state == 1 else "string"
            stop = self._close(text, 0, end) if end else -1
            if stop < 0:
                self.setFormat(0, n, self.fmt[kind])
                self._decorate(text, 0, n, kind)
                self.setCurrentBlockState(state)
                return
            self.setFormat(0, stop, self.fmt[kind])
            self._decorate(text, 0, stop, kind)
            pos = stop
        if self.rx is None:
            if self.lang == "Plain text":                                # URLs still light up in plain text
                for m in _URL.finditer(text):
                    self.setFormat(m.start(), m.end() - m.start(), self.fmt["url"])
            return
        while pos < n:
            m = self.rx.search(text, pos)
            if m is None:
                break
            kind = self._kind_of(m)
            s, e = m.start(), m.end()
            if kind == "bc_open":
                stop = self._close(text, e, self.bc[1])
                if stop < 0:
                    self.setFormat(s, n - s, self.fmt["comment"])
                    self._decorate(text, s, n, "comment")
                    self.setCurrentBlockState(1)
                    return
                self.setFormat(s, stop - s, self.fmt["comment"])
                self._decorate(text, s, stop, "comment")
                pos = stop
                continue
            if kind in ("tq_open", "mlq_open"):
                delim = m.group(0)
                stop = self._close(text, e, delim)
                if stop < 0:
                    self.setFormat(s, n - s, self.fmt["string"])
                    self._decorate(text, s, n, "string")
                    self.setCurrentBlockState(2 if delim == "'''" else 3 if delim == '"""' else 4)
                    return
                self.setFormat(s, stop - s, self.fmt["string"])
                self._decorate(text, s, stop, "string")
                pos = stop
                continue
            if kind == "word":
                w = self.norm(m.group(0).rstrip("?!")) if self.ci else m.group(0).rstrip("?!")
                if w in self.kw:
                    self.setFormat(s, e - s, self.fmt["keyword"])
                elif w in self.const:
                    self.setFormat(s, e - s, self.fmt["const"])
                elif w in self.bi:
                    self.setFormat(s, e - s, self.fmt["bi"])
                elif s > 0 and text[s - 1] == "." and not (e < n and text[e] == "("):
                    self.setFormat(s, e - s, self.fmt["property"])
                elif text[e:e + 1] == "(" or (text[e:e + 2] == " (" and self.lang in ("SQL",)):
                    self.setFormat(s, e - s, self.fmt["func"])
                elif w[:1].isupper() and len(w) > 1 and not w.isupper() and self.lang not in ("Shell", "PKGBUILD"):
                    self.setFormat(s, e - s, self.fmt["type"])
            elif e > s:
                self.setFormat(s, e - s, self.fmt.get(kind, self.fmt["string"]))
                if kind in ("comment", "string"):
                    self._decorate(text, s, e, kind)
            pos = max(e, s + 1)
