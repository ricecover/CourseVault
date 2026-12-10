#!/usr/bin/env python3
r"""
CourseVault — Multi-LMS Course Materials Manager
------------------------------------------------
Zero-dependency desktop application for Canvas, Blackboard Learn, Moodle, and D2L Brightspace:
- Organizes enrolled courses by semester (Y1S1, Y1S2, Y2S1, ...)
- Multi-university Past Exam Papers engine (22+ built-in universities + custom DSpace/Web URL)
- Interactive drag-and-drop pre-download Folder Planner & 5 customizable folder layouts
- Smart categorization, multi-IDE workspace cleanup, .ics deadlines & NotebookLM Study Packs
"""

from __future__ import annotations

import argparse
import bz2
from concurrent.futures import ThreadPoolExecutor, as_completed
import ctypes
from ctypes import wintypes
import gzip
import hashlib
import html as html_lib
import http.cookiejar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import lzma
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Set, Tuple

from lms_clients import (
    BaseLMSClient,
    BlackboardClient,
    CanvasClient,
    CourseInfo,
    D2LClient,
    DownloadCancelledError,
    MaterialItem,
    MoodleClient,
    SUPPORTED_PLATFORMS,
    USER_AGENT,
    browser_sso_login,
    create_lms_client,
    detect_platform,
    extract_course_code,
    format_course_display_name,
    infer_intake_year,
    parse_semester_label,
    sanitize_filename,
)
from past_papers import (
    BaseExamLibraryClient,
    BerkeleyHKNExamClient,
    DSpaceExamLibraryClient,
    MITOCWExamClient,
    PastPaperRecord,
    PolyUExamLibraryClient,
    UNIVERSITIES,
    WebExamBankClient,
    _format_term_label,
    _norm_course_title_strict,
    create_exam_library_client,
    get_past_papers_meta,
    get_university,
    infer_university_from_url,
    list_universities_payload,
)

APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"
SYNC_HISTORY_PATH = APP_DIR / "sync_history.json"
UI_HTML_PATH = APP_DIR / "ui.html"

def get_default_download_dir() -> str:
    """Return empty string so users explicitly choose their own destination folder."""
    return ""


def ensure_accessible_download_dir(raw_path: str) -> str:
    """Validate a user-chosen save folder without imposing any hardcoded default drive."""
    candidate = (raw_path or "").strip()
    if not candidate:
        return ""
    p = Path(candidate)
    drive_root = Path(p.anchor) if p.anchor else None
    if drive_root is None or drive_root.exists():
        return candidate
    return ""


NUMBERED_CATEGORY_NAMES = {
    "Course Info & Syllabus": "01_Course_Info",
    "Lecture Notes": "02_Lectures",
    "Lab Notes": "03_Labs",
    "Tutorial Notes": "04_Tutorials",
    "Assignments": "05_Assignments",
    "Revision & Exam Papers": "06_Revision_Exams",
    "Code": "07_Code",
    "Other Materials": "08_Other",
}

DEFAULT_CUSTOM_LAYOUT = {
    "category_names": dict(NUMBERED_CATEGORY_NAMES),
    "group_units": True,
    "split_code_tracks": True,
    "use_semester_folder": False,
    "extra_folders": [],
}

LAYOUT_PRESETS = ("smart", "numbered", "module", "flat", "custom")


def normalize_rel_folder(raw: str) -> str:
    """Sanitize a user-provided relative folder path safely (no traversal, no drive letters)."""
    if not raw:
        return ""
    text = str(raw).replace("\\", "/").strip()
    # Strip any Windows drive prefix like C:
    text = re.sub(r"^[A-Za-z]:", "", text)
    parts: List[str] = []
    for seg in text.split("/"):
        s = seg.strip()
        if not s or s in (".", ".."):
            continue
        clean = sanitize_filename(s)
        if clean and clean not in (".", "..", "unnamed"):
            parts.append(clean)
    return "/".join(parts)


def sanitize_custom_layout(raw: Optional[dict]) -> dict:
    """Validate and merge a user's custom folder layout template with safe defaults."""
    base = {
        "category_names": dict(DEFAULT_CUSTOM_LAYOUT["category_names"]),
        "group_units": True,
        "split_code_tracks": True,
        "use_semester_folder": False,
        "extra_folders": [],
    }
    if not isinstance(raw, dict):
        return base
    raw_names = raw.get("category_names")
    if isinstance(raw_names, dict):
        for cat in CATEGORIES:
            val = normalize_rel_folder(raw_names.get(cat, ""))
            if val:
                base["category_names"][cat] = val
    if "group_units" in raw:
        base["group_units"] = bool(raw["group_units"])
    if "split_code_tracks" in raw:
        base["split_code_tracks"] = bool(raw["split_code_tracks"])
    if "use_semester_folder" in raw:
        base["use_semester_folder"] = bool(raw["use_semester_folder"])
    raw_extra = raw.get("extra_folders")
    if isinstance(raw_extra, list):
        seen: Set[str] = set()
        clean_extra: List[str] = []
        for f in raw_extra:
            nf = normalize_rel_folder(str(f))
            if nf and nf.lower() not in seen:
                seen.add(nf.lower())
                clean_extra.append(nf)
        base["extra_folders"] = clean_extra
    return base


CODE_RESERVED_KEYWORDS = {
    # Java / Python / C / C++ / JS / Go / Rust keywords illegal as package or module identifiers
    "abstract", "and", "as", "assert", "async", "await", "boolean", "break", "byte",
    "case", "catch", "char", "class", "const", "continue", "def", "default", "del",
    "do", "double", "elif", "else", "enum", "except", "extends", "false", "final",
    "finally", "float", "for", "from", "func", "global", "goto", "if", "implements",
    "import", "in", "instanceof", "int", "interface", "is", "lambda", "long", "match",
    "native", "new", "none", "nonlocal", "not", "null", "or", "package", "pass",
    "private", "protected", "public", "raise", "return", "short", "static", "strictfp",
    "struct", "super", "switch", "synchronized", "this", "throw", "throws", "transient",
    "true", "try", "type", "var", "void", "volatile", "while", "with", "yield",
}

PRESERVED_CODE_FILENAMES = {
    "makefile", "dockerfile", "cmakelists.txt", ".gitignore", ".gitattributes",
    ".editorconfig", ".env", "pom.xml", "build.gradle", "build.gradle.kts",
    "settings.gradle", "settings.gradle.kts", "package.json", "package-lock.json",
    "tsconfig.json", "cargo.toml", "cargo.lock", "go.mod", "go.sum",
    "requirements.txt", "pyproject.toml", "setup.py", "setup.cfg", "readme.md",
}

PRESERVED_CODE_DIR_NAMES = {
    "meta-inf", "web-inf", "node_modules", "__pycache__",
}


def sanitize_code_package_segment(raw: str) -> str:
    """
    Convert a folder segment under Code/ into a legal, space-free package/module identifier
    (safe for Java packages, Python packages, C++/Go/Rust workspaces, and IDEs).
    Examples:
      'Lecture 7 & 8'          -> 'Lecture_7_8'
      'Lab 1'                  -> 'Lab_1'
      'Group Project'          -> 'Group_Project'
      'Assignment 1 (Starter)' -> 'Assignment_1_Starter'
      '2025 Lab 1'             -> 'pkg_2025_Lab_1'
      'default'                -> 'default_pkg'
    """
    text = html_lib.unescape(raw or "").strip()
    if text.lower() in PRESERVED_CODE_DIR_NAMES:
        return text
    # Collapse '&' cleanly so 'Lecture 7 & 8' -> 'Lecture_7_8'
    text = re.sub(r"\s*&\s*", "_", text)
    # Replace spaces, hyphens, parentheses, dots, and any non-identifier chars with '_'
    text = re.sub(r"[^A-Za-z0-9_]+", "_", text)
    text = re.sub(r"_+", "_", text).strip("_")
    if not text:
        return "pkg"
    if text[0].isdigit():
        text = f"pkg_{text}"
    if text.lower() in CODE_RESERVED_KEYWORDS:
        text = f"{text}_pkg"
    return text


def sanitize_code_rel_folder(rel_folder: str, keep_numbered_root: bool = False) -> str:
    """Sanitize every segment in a relative Code/ folder path so it has no spaces and is package-legal."""
    norm = normalize_rel_folder(rel_folder)
    if not norm:
        return ""
    out: List[str] = []
    for idx, seg in enumerate(norm.split("/")):
        if idx == 0 and keep_numbered_root and re.match(r"^\d+_[A-Za-z][A-Za-z0-9_]*$", seg):
            out.append(seg)
        else:
            out.append(sanitize_code_package_segment(seg))
    return "/".join(out)


STRICT_IDENTIFIER_CODE_EXTS = {".java", ".kt", ".py", ".pyw", ".scala"}

CPP_HEADER_EXTS = {".h", ".hpp", ".hh", ".hxx"}
CPP_SOURCE_EXTS = {".c", ".cpp", ".cc", ".cxx", ".h", ".hpp", ".hh", ".hxx"}

MANAGED_PROJECT_EXACT_MARKERS = {
    # JVM
    "pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts",
    # JS / TS
    "package.json", "tsconfig.json", "jsconfig.json",
    # Python
    "pyproject.toml", "setup.py", "setup.cfg",
    # C / C++
    "cmakelists.txt", "makefile", "gnumakefile", "meson.build",
    # Rust / Go
    "cargo.toml", "go.mod",
}
MANAGED_PROJECT_SUFFIX_MARKERS = (".csproj", ".fsproj", ".vbproj", ".sln")


def sanitize_code_filename(raw: str) -> str:
    """
    Ensure a coding source file has NO spaces and a legal name while respecting each language's
    import model:
      - Package/module identifier languages (.java, .kt, .py, .pyw, .scala): strict [A-Za-z0-9_]
        identifier stem, no leading digits, no reserved keywords.
      - Path-based languages (.js, .ts, .tsx, .css, .html, .c, .cpp, .h, .go, .rs, .cs, .yml, ...):
        remove spaces & illegal chars while preserving kebab-case hyphens ('my-component.tsx')
        and compound suffixes ('types.d.ts', 'vite.config.ts').
    """
    cleaned = sanitize_filename(raw or "", allow_leading_dot=True)
    if cleaned.lower() in PRESERVED_CODE_FILENAMES or cleaned.startswith("."):
        return cleaned.replace(" ", "_")

    p = Path(cleaned)
    ext = p.suffix
    stem = p.stem
    if not ext:
        return sanitize_code_package_segment(cleaned)

    ext_clean = re.sub(r"\s+", "", ext)
    if ext_clean.lower() in STRICT_IDENTIFIER_CODE_EXTS:
        # Strict identifier stem for Java / Kotlin / Python / Scala modules & classes
        stem = re.sub(r"\s*&\s*", "_", stem)
        stem = re.sub(r"[^A-Za-z0-9_]+", "_", stem)
        stem = re.sub(r"_+", "_", stem).strip("_")
        if not stem:
            stem = "Main" if ext_clean.lower() == ".java" else "code_file"
        if stem[0].isdigit():
            stem = f"F_{stem}"
        if stem.lower() in CODE_RESERVED_KEYWORDS:
            stem = f"{stem}_file"
        return f"{stem}{ext_clean}"

    # Path-based languages (JS/TS/Web/C/C++/Go/Rust/C#/Config): eliminate spaces while keeping '-' and compound dots
    stem = re.sub(r"\s*&\s*", "_", stem)
    stem = re.sub(r"\s+", "_", stem)
    stem = re.sub(r"[^A-Za-z0-9_.\-]+", "_", stem)
    stem = re.sub(r"_+", "_", stem).strip("_.")
    if not stem:
        stem = "code_file"
    return f"{stem}{ext_clean}"


def _strip_java_comments_keep_len(text: str) -> str:
    """Replace Java // and /* */ comments with spaces while preserving exact character offsets."""
    out = list(text)
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            while i < n and text[i] != "\n":
                out[i] = " "
                i += 1
        elif ch == "/" and nxt == "*":
            out[i] = " "
            out[i + 1] = " "
            i += 2
            while i < n:
                if text[i] == "*" and i + 1 < n and text[i + 1] == "/":
                    out[i] = " "
                    out[i + 1] = " "
                    i += 2
                    break
                if text[i] != "\n":
                    out[i] = " "
                i += 1
        elif ch in ('"', "'"):
            q = ch
            i += 1
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                if text[i] == q:
                    i += 1
                    break
                i += 1
        else:
            i += 1
    return "".join(out)


def _find_java_package_span(text: str) -> Optional[Tuple[int, int, str]]:
    """
    Locate a top-level Java package declaration outside comments/strings.
    Also repairs accidental malformed 'package.Foo;' syntax if present.
    Returns (start_idx, end_idx, old_pkg_name) or None.
    """
    masked = _strip_java_comments_keep_len(text)
    # Match valid 'package foo.bar;' OR malformed 'package.foo.bar;' before first type declaration
    m_type = re.search(r"\b(?:class|interface|enum|record)\b", masked)
    head = masked[: m_type.start()] if m_type else masked
    m = re.search(r"(?<![A-Za-z0-9_])package(?:\s+|\.)([A-Za-z_][A-Za-z0-9_.]*)\s*;", head)
    if not m:
        return None
    return m.start(), m.end(), m.group(1).strip()


def _find_java_insert_offset(text: str) -> int:
    """
    Find the safest top offset to insert 'package ...;'.
    Skips UTF-8 BOM and non-Javadoc file license comments ('/* ... */' with single '*', or '// ...'),
    but NEVER skips '/** ... */' Javadoc comments so class Javadocs stay attached to the class.
    """
    n = len(text)
    i = 1 if text.startswith("\ufeff") else 0
    while i < n:
        while i < n and text[i] in " \t\r\n":
            i += 1
        # Stop BEFORE Javadoc '/**' so package sits above class Javadoc!
        if i + 2 < n and text[i : i + 3] == "/**":
            break
        if i + 1 < n and text[i : i + 2] == "/*":
            end = text.find("*/", i + 2)
            if end == -1:
                break
            i = end + 2
            if i < n and text[i] == "\r":
                i += 1
            if i < n and text[i] == "\n":
                i += 1
            continue
        if i + 1 < n and text[i : i + 2] == "//":
            nl = text.find("\n", i + 2)
            i = (nl + 1) if nl != -1 else n
            continue
        break
    return i


def _find_top_level_public_java_type(text: str) -> Optional[str]:
    """Return the identifier of a top-level `public class|interface|enum|record <Name>` if present."""
    masked = _strip_java_comments_keep_len(text)
    depth = 0
    i = 0
    n = len(masked)
    top_chunks: List[str] = []
    chunk_start = 0
    while i < n:
        ch = masked[i]
        if ch == "{":
            if depth == 0:
                top_chunks.append(masked[chunk_start:i])
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
            if depth == 0:
                chunk_start = i + 1
        i += 1
    if depth == 0 and chunk_start < n:
        top_chunks.append(masked[chunk_start:])
    top_text = "\n".join(top_chunks)
    m = re.search(
        r"\bpublic\s+(?:(?:abstract|final|strictfp|sealed|non-sealed)\s+)*(?:class|interface|enum|record)\s+([A-Za-z_][A-Za-z0-9_]*)\b",
        top_text,
    )
    return m.group(1) if m else None


def _merge_json_settings_file(settings_path: Path, updates: dict) -> bool:
    """Safely merge `updates` into a `.vscode/settings.json` file (deep-merging dicts) without losing user keys."""
    existing: dict = {}
    if settings_path.is_file():
        try:
            loaded = json.loads(settings_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except Exception:
            existing = {}
    changed = False
    for k, v in updates.items():
        if isinstance(v, dict) and isinstance(existing.get(k), dict):
            sub = dict(existing[k])
            sub_changed = False
            for sk, sv in v.items():
                if sub.get(sk) != sv:
                    sub[sk] = sv
                    sub_changed = True
            if sub_changed:
                existing[k] = sub
                changed = True
        elif existing.get(k) != v:
            existing[k] = v
            changed = True
    if changed or not settings_path.is_file():
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        settings_path.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return True
    return False


_CODE_DIR_NAME_RE = re.compile(r"^(?:\d+[_.\-\s]+)?(?:source[_\s]*)?codes?$", re.I)


def resolve_code_root(
    target_dir: Path, course_dir: Optional[Path] = None
) -> Tuple[Path, Optional[Path]]:
    """
    Authoritative multi-language source-root resolver. Given either `<Course Root>`,
    `<Course Root>/Code` (or `07_Code`), or a standalone project folder, returns
    `(code_root, inferred_course_dir)`:
      - Explicit `course_dir` is respected as-is.
      - If `target_dir` is a course folder containing a `Code` / `07_Code` subfolder (and no
        code files outside it), resolves `(target_dir / Code, target_dir)`.
      - If `target_dir` itself is named `Code` / `07_Code`, infers `course_dir = target_dir.parent`.
      - For standalone code directories, returns `(target_dir, None)` so the parent folder is untouched.
    """
    target = Path(target_dir).resolve()
    if course_dir is not None:
        return target, Path(course_dir).resolve()

    if target.is_dir():
        code_children = [
            d for d in sorted(target.iterdir())
            if d.is_dir() and _CODE_DIR_NAME_RE.match(d.name)
        ]
        if code_children:
            skip_dirs = {"out", "build", "target", "node_modules", "__pycache__"}
            outer_code = False
            child_names = {c.name for c in code_children}
            for fp in target.rglob("*"):
                if not fp.is_file() or fp.suffix.lower() not in CODE_EXTENSIONS:
                    continue
                rel_parts = fp.relative_to(target).parts
                if any(part.startswith(".") or part.lower() in skip_dirs for part in rel_parts[:-1]):
                    continue
                if rel_parts and rel_parts[0] in child_names:
                    continue
                outer_code = True
                break
            if not outer_code:
                return code_children[0].resolve(), target

    if _CODE_DIR_NAME_RE.match(target.name) and target.parent.exists() and target.parent != target:
        return target, target.parent.resolve()

    return target, None


resolve_java_source_root = resolve_code_root


def _find_managed_project_roots(code_root: Path) -> List[Path]:
    """
    Detect self-managed build/package project roots (Maven, Gradle, npm/TS, Cargo, Go, CMake/Make,
    Python pyproject/setup, .NET csproj/sln) inside `code_root` so their internal layout is preserved.
    """
    skip_dirs = {"out", "build", "target", "node_modules", "__pycache__", ".venv", "venv"}
    roots: List[Path] = []
    seen = set()
    for fp in sorted(code_root.rglob("*")):
        if not fp.is_file():
            continue
        rel_parts = fp.relative_to(code_root).parts
        if any(part.startswith(".") or part.lower() in skip_dirs for part in rel_parts[:-1]):
            continue
        nl = fp.name.lower()
        if nl in MANAGED_PROJECT_EXACT_MARKERS or any(nl.endswith(s) for s in MANAGED_PROJECT_SUFFIX_MARKERS):
            rp = fp.parent.resolve()
            if rp not in seen:
                seen.add(rp)
                roots.append(rp)
    return roots


def _is_inside_roots(path: Path, roots: List[Path], strict_descendant: bool = False) -> bool:
    if not roots:
        return False
    rp = path.resolve()
    for mb in roots:
        if strict_descendant:
            if mb in rp.parents:
                return True
        else:
            if rp == mb or mb in rp.parents:
                return True
    return False


def detect_code_languages(code_root: Path) -> set:
    """Detect all programming language families present inside `code_root`."""
    langs = set()
    if not code_root.exists() or not code_root.is_dir():
        return langs
    skip_dirs = {"out", "build", "target", "node_modules", "__pycache__", ".venv", "venv"}
    for fp in code_root.rglob("*"):
        if not fp.is_file():
            continue
        rel_parts = fp.relative_to(code_root).parts
        if any(part.startswith(".") or part.lower() in skip_dirs for part in rel_parts[:-1]):
            continue
        ext = fp.suffix.lower()
        nl = fp.name.lower()
        if ext == ".java":
            langs.add("java")
        elif ext in {".kt", ".kts"}:
            langs.add("kotlin")
        elif ext in {".py", ".pyw", ".ipynb"} or nl in {"pyproject.toml", "setup.py", "requirements.txt"}:
            langs.add("python")
        elif ext in CPP_SOURCE_EXTS or nl in {"cmakelists.txt", "makefile"}:
            langs.add("cpp")
        elif ext == ".rs" or nl == "cargo.toml":
            langs.add("rust")
        elif ext == ".go" or nl == "go.mod":
            langs.add("go")
        elif ext in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte"} or nl in {"package.json", "tsconfig.json"}:
            langs.add("web")
        elif ext == ".cs" or nl.endswith((".csproj", ".sln")):
            langs.add("csharp")
    return langs


def _collect_python_extra_paths(code_root: Path, base_dir: Path, max_paths: int = 48) -> List[str]:
    """Collect relative Python source roots (`Code/`, `src/`, and module directories) for Pylance/Pyright."""
    skip_dirs = {"out", "build", "target", "node_modules", "__pycache__", ".venv", "venv"}
    ordered: List[str] = []
    seen = set()

    def _add(p: Path):
        if len(ordered) >= max_paths:
            return
        try:
            rel = p.resolve().relative_to(base_dir.resolve()).as_posix()
        except ValueError:
            return
        val = rel if rel else "."
        if val not in seen:
            seen.add(val)
            ordered.append(val)

    _add(code_root)
    # Prioritize explicit `src/` directories first
    for dp in sorted(code_root.rglob("src")):
        if dp.is_dir():
            rel_parts = dp.relative_to(code_root).parts
            if not any(part.startswith(".") or part.lower() in skip_dirs for part in rel_parts):
                _add(dp)
    # Add unit directories containing `.py` files so sibling local imports (`import helper`) resolve cleanly
    py_dirs = sorted(
        {
            fp.parent
            for fp in code_root.rglob("*.py")
            if fp.is_file()
            and not any(part.startswith(".") or part.lower() in skip_dirs for part in fp.relative_to(code_root).parts[:-1])
        },
        key=lambda d: (len(d.parts), str(d).lower()),
    )
    for d in py_dirs:
        # If a directory is a Python package (`__init__.py`), add its parent so `import pkg.mod` resolves
        if (d / "__init__.py").is_file() and d != code_root:
            _add(d.parent)
        _add(d)
    return ordered


def _collect_cpp_include_paths(code_root: Path, base_dir: Path, max_paths: int = 48) -> List[str]:
    """Collect `${workspaceFolder}/...` include paths for C/C++ IntelliSense."""
    skip_dirs = {"out", "build", "target", "node_modules", "__pycache__"}
    ordered: List[str] = []
    seen = set()

    def _ws_rel(p: Path) -> Optional[str]:
        try:
            rel = p.resolve().relative_to(base_dir.resolve()).as_posix()
        except ValueError:
            return None
        return f"${{workspaceFolder}}/{rel}" if rel else "${workspaceFolder}"

    def _add_str(s: Optional[str]):
        if s and s not in seen and len(ordered) < max_paths:
            seen.add(s)
            ordered.append(s)

    root_tok = _ws_rel(code_root)
    _add_str(root_tok)
    if root_tok:
        _add_str(f"{root_tok}/**")
    # Add explicit include/inc/header directories
    hdr_dirs = sorted(
        {
            fp.parent
            for fp in code_root.rglob("*")
            if fp.is_file()
            and fp.suffix.lower() in CPP_HEADER_EXTS
            and not any(part.startswith(".") or part.lower() in skip_dirs for part in fp.relative_to(code_root).parts[:-1])
        },
        key=lambda d: (len(d.parts), str(d).lower()),
    )
    for d in hdr_dirs:
        _add_str(_ws_rel(d))
    return ordered


def _collect_cargo_tomls(code_root: Path, base_dir: Path) -> List[str]:
    skip_dirs = {"out", "build", "target", "node_modules", "__pycache__"}
    out: List[str] = []
    for fp in sorted(code_root.rglob("Cargo.toml")):
        if not fp.is_file():
            continue
        rel_parts = fp.relative_to(code_root).parts
        if any(part.startswith(".") or part.lower() in skip_dirs for part in rel_parts[:-1]):
            continue
        try:
            out.append(fp.resolve().relative_to(base_dir.resolve()).as_posix())
        except ValueError:
            pass
    return out


def _build_vscode_settings_for_base(
    code_root: Path, base_dir: Path, languages: set
) -> dict:
    """Build merged VS Code settings payload for a given workspace root (`base_dir`)."""
    try:
        rel_code = code_root.resolve().relative_to(base_dir.resolve()).as_posix()
    except ValueError:
        return {}
    if rel_code.startswith(".."):
        return {}
    is_same = (rel_code == "" or rel_code == ".")
    prefix = "" if is_same else f"{rel_code}/"

    updates: dict = {}

    if "java" in languages:
        updates["java.project.sourcePaths"] = ["."] if is_same else [rel_code]
        updates["java.project.outputPath"] = f"{prefix}out"
        updates["java.project.referencedLibraries"] = [
            f"{prefix}**/lib/**/*.jar",
            f"{prefix}**/libs/**/*.jar",
            "lib/**/*.jar",
        ]

    if "python" in languages:
        extra = _collect_python_extra_paths(code_root, base_dir)
        updates["python.analysis.extraPaths"] = extra
        updates["python.autoComplete.extraPaths"] = extra
        py_root_expr = "${workspaceFolder}" if is_same else f"${{workspaceFolder}}/{rel_code}"
        updates["terminal.integrated.env.windows"] = {"PYTHONPATH": f"{py_root_expr};${{env:PYTHONPATH}}"}
        updates["terminal.integrated.env.osx"] = {"PYTHONPATH": f"{py_root_expr}:${{env:PYTHONPATH}}"}
        updates["terminal.integrated.env.linux"] = {"PYTHONPATH": f"{py_root_expr}:${{env:PYTHONPATH}}"}

    if "cpp" in languages:
        inc = _collect_cpp_include_paths(code_root, base_dir)
        if inc:
            updates["C_Cpp.default.includePath"] = inc

    if "rust" in languages:
        cargos = _collect_cargo_tomls(code_root, base_dir)
        if cargos:
            updates["rust-analyzer.linkedProjects"] = cargos

    return updates


def write_unified_ide_config(
    code_root: Path,
    course_dir: Optional[Path] = None,
    languages: Optional[set] = None,
) -> dict:
    """
    Write authoritative multi-language VS Code / Cursor workspace settings (`java.project.sourcePaths`,
    `python.analysis.extraPaths` + `PYTHONPATH`, `C_Cpp.default.includePath`, `rust-analyzer.linkedProjects`)
    into BOTH `<Course Root>/.vscode/settings.json` and `<Code Root>/.vscode/settings.json` so
    opening either folder resolves imports, packages, headers, and crates cleanly with zero red squiggles.
    """
    code_root, course_dir = resolve_code_root(code_root, course_dir=course_dir)
    langs = set(languages) if languages is not None else detect_code_languages(code_root)
    if not langs:
        return {"written": [], "languages": []}

    written: List[str] = []
    # 1. Config inside Code/.vscode/settings.json (when opening Code/ directly)
    code_updates = _build_vscode_settings_for_base(code_root, code_root, langs)
    if code_updates:
        code_settings = code_root / ".vscode" / "settings.json"
        if _merge_json_settings_file(code_settings, code_updates):
            written.append(str(code_settings))

    # 2. Config inside <Course Root>/.vscode/settings.json (when opening the whole course folder)
    if course_dir is not None and course_dir != code_root:
        course_updates = _build_vscode_settings_for_base(code_root, course_dir, langs)
        if course_updates:
            course_settings = course_dir / ".vscode" / "settings.json"
            if _merge_json_settings_file(course_settings, course_updates):
                written.append(str(course_settings))

    return {"written": written, "languages": sorted(langs)}


def write_unified_java_ide_config(code_root: Path, course_dir: Optional[Path] = None) -> dict:
    """Backward-compatible wrapper that writes Java-specific VS Code source-root settings."""
    return write_unified_ide_config(code_root, course_dir=course_dir, languages={"java"})


def _sync_cpp_header_includes(renamed_headers: List[Tuple[Path, str, str]]) -> int:
    """Update sibling `#include "old header.h"` references when a space-containing C/C++ header was sanitized."""
    updated = 0
    by_dir: Dict[Path, List[Tuple[str, str]]] = {}
    for parent_dir, old_name, new_name in renamed_headers:
        by_dir.setdefault(parent_dir, []).append((old_name, new_name))
    for parent_dir, pairs in by_dir.items():
        if not parent_dir.is_dir():
            continue
        for fp in parent_dir.iterdir():
            if not fp.is_file() or fp.suffix.lower() not in CPP_SOURCE_EXTS:
                continue
            try:
                txt = fp.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                txt = fp.read_text(encoding="latin-1")
            except OSError:
                continue
            new_txt = txt
            for old_h, new_h in pairs:
                pattern = re.compile(
                    r'(#\s*include\s*")((?:[^"\r\n]*/)?)' + re.escape(old_h) + r'(")'
                )
                new_txt = pattern.sub(lambda m: f"{m.group(1)}{m.group(2)}{new_h}{m.group(3)}", new_txt)
            if new_txt != txt:
                try:
                    fp.write_text(new_txt, encoding="utf-8")
                    updated += 1
                except OSError:
                    pass
    return updated


def _sanitize_code_tree_paths(root_dir: Path, managed_roots: Optional[List[Path]] = None) -> dict:
    """
    Ensure every standalone non-hidden subdirectory and code filename under `root_dir` has no
    spaces and follows language-appropriate naming rules, strip boilerplate source-jar META-INF
    wrappers, and NEVER rename files/directories inside self-managed build projects
    (Maven/Gradle/npm/Cargo/Go/CMake/Make/pyproject/.NET).
    """
    stats: dict = {"renamed_dirs": 0, "renamed_files": 0, "cpp_includes_updated": 0}
    if not root_dir.exists() or not root_dir.is_dir():
        return stats

    m_roots = managed_roots if managed_roots is not None else _find_managed_project_roots(root_dir)
    skip_dirs = {"out", "build", "target", "node_modules", "__pycache__", ".venv", "venv"}

    # 0. Remove trivial source-jar META-INF/MANIFEST.MF wrappers (no Main-Class, no services)
    for meta_dir in [p for p in root_dir.rglob("*") if p.is_dir() and p.name.upper() == "META-INF"]:
        if _is_inside_roots(meta_dir, m_roots, strict_descendant=False):
            continue
        children = list(meta_dir.rglob("*"))
        files = [c for c in children if c.is_file()]
        if len(files) == 1 and files[0].name.upper() == "MANIFEST.MF":
            try:
                mf_txt = files[0].read_text(encoding="utf-8", errors="ignore")
                if "main-class:" not in mf_txt.lower() and len(mf_txt.strip().splitlines()) <= 5:
                    shutil.rmtree(meta_dir, ignore_errors=True)
            except OSError:
                pass

    # 1. Rename standalone code files (skipping managed project interiors & hidden dot-folders)
    renamed_headers: List[Tuple[Path, str, str]] = []
    for fp in sorted([p for p in root_dir.rglob("*") if p.is_file()], key=lambda x: len(x.parts), reverse=True):
        rel_parts = fp.relative_to(root_dir).parts
        if any(part.startswith(".") or part.lower() in skip_dirs for part in rel_parts[:-1]):
            continue
        if fp.name.startswith("."):
            continue
        if _is_inside_roots(fp, m_roots, strict_descendant=False):
            continue
        ext = fp.suffix.lower()
        if ext not in CODE_EXTENSIONS and " " not in fp.name:
            continue
        new_name = sanitize_code_filename(fp.name) if ext in CODE_EXTENSIONS else re.sub(r"\s+", "_", fp.name)
        if new_name != fp.name:
            old_name = fp.name
            target = fp.with_name(new_name)
            if target.exists() and target != fp:
                stem, sfx = Path(new_name).stem, Path(new_name).suffix
                idx = 2
                while fp.with_name(f"{stem}_{idx}{sfx}").exists():
                    idx += 1
                target = fp.with_name(f"{stem}_{idx}{sfx}")
            try:
                fp.rename(target)
                stats["renamed_files"] += 1
                if ext in CPP_HEADER_EXTS:
                    renamed_headers.append((target.parent, old_name, target.name))
            except OSError:
                pass

    # 1b. Sync sibling C/C++ #include directives BEFORE step 2 renames parent directories
    if renamed_headers:
        stats["cpp_includes_updated"] = _sync_cpp_header_includes(renamed_headers)

    # 2. Rename standalone directories bottom-up (skipping managed project interiors)
    for dp in sorted([p for p in root_dir.rglob("*") if p.is_dir()], key=lambda x: len(x.parts), reverse=True):
        rel_parts = dp.relative_to(root_dir).parts
        if any(part.startswith(".") for part in rel_parts):
            continue
        if dp.name.lower() in PRESERVED_CODE_DIR_NAMES or dp.name.lower() in skip_dirs:
            continue
        # Never rename directories strictly inside a managed project (e.g. components/my-ui inside package.json)
        if _is_inside_roots(dp, m_roots, strict_descendant=True):
            continue
        new_dname = sanitize_code_package_segment(dp.name)
        if new_dname != dp.name:
            target = dp.with_name(new_dname)
            if target.exists() and target != dp:
                for child in sorted(dp.rglob("*")):
                    c_rel = child.relative_to(dp)
                    c_dst = target / c_rel
                    if child.is_dir():
                        c_dst.mkdir(parents=True, exist_ok=True)
                    else:
                        c_dst.parent.mkdir(parents=True, exist_ok=True)
                        if not c_dst.exists():
                            shutil.copy2(child, c_dst)
                shutil.rmtree(dp, ignore_errors=True)
                stats["renamed_dirs"] += 1
            else:
                try:
                    dp.rename(target)
                    stats["renamed_dirs"] += 1
                except OSError:
                    pass

    return stats


def _normalize_kotlin_packages(
    code_root: Path, managed_roots: Optional[List[Path]] = None
) -> dict:
    """Sync standalone `.kt` `package <subpath>` headers & unit-local `import`s (outside Gradle/Maven)."""
    code_root = Path(code_root).resolve()
    m_roots = managed_roots if managed_roots is not None else _find_managed_project_roots(code_root)
    skip_dirs = {"out", "build", "target", "node_modules", "__pycache__"}
    rep = {"scanned": 0, "updated": 0, "imports_updated": 0}

    kt_files = []
    for fp in sorted(code_root.rglob("*.kt")):
        if not fp.is_file():
            continue
        rel_parts = fp.relative_to(code_root).parts
        if any(part.startswith(".") or part.lower() in skip_dirs for part in rel_parts[:-1]):
            continue
        if _is_inside_roots(fp, m_roots, strict_descendant=False):
            continue
        kt_files.append(fp)

    rep["scanned"] = len(kt_files)
    if not kt_files:
        return rep

    unit_maps: Dict[Path, Dict[str, str]] = {}
    records = []
    for fp in kt_files:
        rel_dir_parts = fp.parent.relative_to(code_root).parts
        if not rel_dir_parts:
            continue
        new_pkg = ".".join(rel_dir_parts)
        try:
            raw_text = fp.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            raw_text = fp.read_text(encoding="latin-1")
        masked = _strip_java_comments_keep_len(raw_text)
        m_decl = re.search(r"\b(?:class|interface|object|fun|val|var|typealias|enum)\b", masked)
        head = masked[: m_decl.start()] if m_decl else masked
        m_pkg = re.search(r"(?<![A-Za-z0-9_])package(?:\s+|\.)([A-Za-z_][A-Za-z0-9_.]*)[ \t]*;?", head)
        pkg_span = (m_pkg.start(), m_pkg.end(), m_pkg.group(1).strip()) if m_pkg else None
        old_pkg = pkg_span[2] if pkg_span else ""
        unit_root = fp.parent
        if old_pkg and new_pkg.endswith("." + old_pkg):
            cand = fp.parent
            for _ in range(len(old_pkg.split("."))):
                cand = cand.parent
            if code_root in cand.parents or cand == code_root:
                unit_root = cand
        if old_pkg and old_pkg != new_pkg:
            unit_maps.setdefault(unit_root, {})[old_pkg] = new_pkg
        records.append({"path": fp, "text": raw_text, "pkg_span": pkg_span, "new_pkg": new_pkg, "unit_root": unit_root})

    for rec in records:
        fp = rec["path"]
        text = rec["text"]
        new_pkg = rec["new_pkg"]
        pkg_span = rec["pkg_span"]
        eol = "\r\n" if "\r\n" in text else "\n"
        updated = text
        expected_stmt = f"package {new_pkg}"
        if pkg_span is not None:
            s_i, e_i, _ = pkg_span
            if updated[s_i:e_i].rstrip(";").strip() != expected_stmt:
                updated = updated[:s_i] + expected_stmt + updated[e_i:]
        else:
            ins = _find_java_insert_offset(updated)
            prefix, suffix = updated[:ins], updated[ins:]
            sep_b = "" if (not prefix or prefix.endswith("\n") or prefix == "\ufeff") else eol
            sep_a = (eol + eol) if suffix and not suffix.startswith(("\r", "\n")) else eol
            updated = prefix + sep_b + expected_stmt + sep_a + suffix

        local_map: Dict[str, str] = {}
        cur = rec["unit_root"]
        while True:
            if cur in unit_maps:
                for k, v in unit_maps[cur].items():
                    local_map.setdefault(k, v)
            if cur == code_root or cur.parent == cur:
                break
            cur = cur.parent
        if local_map:
            sorted_maps = sorted(local_map.items(), key=lambda kv: -len(kv[0]))
            masked = _strip_java_comments_keep_len(updated)
            edits = []
            for m in re.finditer(r"(?<![A-Za-z0-9_])import\s+([A-Za-z_][A-Za-z0-9_.]*(?:\.\*)?)", masked):
                imp = m.group(1)
                for old_p, new_p in sorted_maps:
                    if imp.startswith(new_p + ".") or imp == new_p:
                        break
                    if imp.startswith(old_p + "."):
                        edits.append((m.start(), m.end(), f"import {new_p}{imp[len(old_p):]}"))
                        rep["imports_updated"] += 1
                        break
            for s_i, e_i, rep_s in reversed(edits):
                updated = updated[:s_i] + rep_s + updated[e_i:]

        if updated != text:
            try:
                fp.write_text(updated, encoding="utf-8")
                rep["updated"] += 1
            except OSError:
                pass
    return rep


def configure_code_workspace(
    target_dir: Path,
    sanitize_names: bool = True,
    course_dir: Optional[Path] = None,
    write_ide_config: bool = True,
) -> dict:
    """
    Unified multi-language workspace configurator for `<Course Root>` / `<Course Root>/Code`:
      - Resolves authoritative `code_root` & `course_dir`.
      - Detects & protects self-managed build projects (Maven, Gradle, npm/TS, Cargo, Go, CMake/Make,
        pyproject/setup.py, .NET csproj/sln).
      - Applies language-aware path sanitization + syncs `#include` for renamed standalone C/C++ headers.
      - Normalizes standalone Java & Kotlin package/import declarations and public class casing.
      - Writes unified `.vscode/settings.json` in both `<Course Root>` and `<Code Root>` tailored
        to every detected language (Java sourcePaths, Python extraPaths + PYTHONPATH, C/C++ includePath,
        Rust linkedProjects).
    """
    code_root, resolved_course_dir = resolve_code_root(target_dir, course_dir=course_dir)
    report: dict = {
        "source_root": str(code_root),
        "course_dir": str(resolved_course_dir) if resolved_course_dir else "",
        "languages": [],
        "managed_projects": [],
        "renamed_dirs": 0,
        "renamed_files": 0,
        "cpp_includes_updated": 0,
        "java": {},
        "kotlin": {},
        "ide_configs_written": [],
    }
    if not code_root.exists() or not code_root.is_dir():
        return report

    managed_roots = _find_managed_project_roots(code_root)
    report["managed_projects"] = [str(p.relative_to(code_root).as_posix()) or "." for p in managed_roots]

    if sanitize_names:
        r_stats = _sanitize_code_tree_paths(code_root, managed_roots=managed_roots)
        report["renamed_dirs"] = r_stats["renamed_dirs"]
        report["renamed_files"] = r_stats["renamed_files"]
        report["cpp_includes_updated"] = r_stats.get("cpp_includes_updated", 0)
        # Re-scan managed roots in case an outer wrapper folder above a managed project was sanitized
        managed_roots = _find_managed_project_roots(code_root)
        report["managed_projects"] = [str(p.relative_to(code_root).as_posix()) or "." for p in managed_roots]

    langs = detect_code_languages(code_root)
    report["languages"] = sorted(langs)

    if "java" in langs:
        report["java"] = normalize_java_packages(
            code_root, sanitize_names=False, course_dir=resolved_course_dir, write_ide_config=False
        )
    if "kotlin" in langs:
        report["kotlin"] = _normalize_kotlin_packages(code_root, managed_roots=managed_roots)

    if write_ide_config and langs:
        ide_rep = write_unified_ide_config(code_root, course_dir=resolved_course_dir, languages=langs)
        report["ide_configs_written"] = ide_rep["written"]

    return report


def normalize_java_packages(
    code_root: Path,
    sanitize_names: bool = True,
    course_dir: Optional[Path] = None,
    write_ide_config: bool = True,
) -> dict:
    """
    Unify `code_root` (e.g., Code/) as ONE single Java Sources Root so every `.java` file:
      1. Lives in a space-free, legal named package directory (never the unnamed default package).
      2. Matches its `public class/interface/enum/record` filename casing (fixing e.g. HeapSort.java -> Heapsort.java).
      3. Declares `package <exact.subpath>;` at the top of the file (above class Javadoc), matching
         its exact relative directory path under `code_root`.
      4. Automatically updates sibling/internal `import` statements inside the same sub-project.
      5. Writes `.vscode/settings.json` (`java.project.sourcePaths`) in both `<Course Root>` and `<Code Root>`
         so VS Code / Eclipse JDT.LS locks onto `code_root` as the single source root immediately.
      6. Leaves self-contained Maven (`pom.xml`) / Gradle (`build.gradle`) sub-projects untouched.
    Idempotent: running multiple times produces 0 changes after the first normalization.
    """
    code_root, resolved_course_dir = resolve_java_source_root(code_root, course_dir=course_dir)
    report = {
        "source_root": str(code_root),
        "course_dir": str(resolved_course_dir) if resolved_course_dir else "",
        "scanned": 0,
        "updated": 0,
        "imports_updated": 0,
        "renamed_dirs": 0,
        "renamed_files": 0,
        "public_type_renames": 0,
        "ide_configs_written": [],
        "root_default_files": [],
    }
    if not code_root.exists() or not code_root.is_dir():
        return report

    if sanitize_names:
        r_stats = _sanitize_code_tree_paths(code_root)
        report["renamed_dirs"] = r_stats["renamed_dirs"]
        report["renamed_files"] = r_stats["renamed_files"]

    skip_dirs = {"out", "build", "target", "node_modules", "__pycache__"}

    # Detect self-managed Maven / Gradle project roots inside code_root so we don't break their pom.xml/gradle layout
    managed_build_roots: List[Path] = []
    for marker in ("pom.xml", "build.gradle", "build.gradle.kts"):
        for mp in code_root.rglob(marker):
            rel_parts = mp.relative_to(code_root).parts
            if any(part.startswith(".") or part.lower() in skip_dirs for part in rel_parts[:-1]):
                continue
            managed_build_roots.append(mp.parent.resolve())

    def _inside_managed_build(p: Path) -> bool:
        rp = p.resolve()
        return any(rp == mb or mb in rp.parents for mb in managed_build_roots)

    raw_java_files: List[Path] = []
    for fp in sorted(code_root.rglob("*.java")):
        if not fp.is_file():
            continue
        rel_parts = fp.relative_to(code_root).parts
        if any(part.startswith(".") or part.lower() in skip_dirs for part in rel_parts[:-1]):
            continue
        if _inside_managed_build(fp):
            continue
        raw_java_files.append(fp)

    # Pass 0: Align filename with top-level `public class|interface|enum|record <Name>` (JLS §7.6)
    java_files: List[Path] = []
    for fp in raw_java_files:
        try:
            txt0 = fp.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            txt0 = fp.read_text(encoding="latin-1")
        pub_type = _find_top_level_public_java_type(txt0)
        if pub_type and f"{pub_type}.java" != fp.name:
            desired = fp.with_name(f"{pub_type}.java")
            if fp.name.lower() == desired.name.lower():
                # Case-only rename on Windows NTFS requires 2-step rename via temporary filename
                tmp_case = fp.with_name(f"{fp.name}.__case_tmp__")
                try:
                    fp.rename(tmp_case)
                    tmp_case.rename(desired)
                    fp = desired
                    report["public_type_renames"] += 1
                except OSError:
                    if tmp_case.exists() and not fp.exists():
                        try:
                            tmp_case.rename(fp)
                        except OSError:
                            pass
            elif not desired.exists():
                try:
                    fp.rename(desired)
                    fp = desired
                    report["public_type_renames"] += 1
                except OSError:
                    pass
        java_files.append(fp)

    report["scanned"] = len(java_files)
    if not java_files:
        return report

    if write_ide_config:
        ide_rep = write_unified_java_ide_config(code_root, course_dir=resolved_course_dir)
        report["ide_configs_written"] = ide_rep["written"]

    # Pass 1: Read files, compute exact expected package, and infer sub-project root mappings
    file_records: List[dict] = []
    unit_pkg_maps: Dict[Path, Dict[str, List[str]]] = {}
    pkg_stems: Dict[str, set] = {}

    for fp in java_files:
        rel_dir_parts = fp.parent.relative_to(code_root).parts
        if not rel_dir_parts:
            report["root_default_files"].append(fp.name)
            continue
        new_pkg = ".".join(rel_dir_parts)
        pkg_stems.setdefault(new_pkg, set()).add(fp.stem)
        try:
            raw_text = fp.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            raw_text = fp.read_text(encoding="latin-1")

        pkg_span = _find_java_package_span(raw_text)
        old_pkg = pkg_span[2] if pkg_span else ""

        unit_root = fp.parent
        if old_pkg and new_pkg.endswith("." + old_pkg):
            old_depth = len(old_pkg.split("."))
            cand = fp.parent
            for _ in range(old_depth):
                cand = cand.parent
            if code_root in cand.parents or cand == code_root:
                unit_root = cand
        elif "src" in rel_dir_parts:
            src_idx = len(rel_dir_parts) - 1 - rel_dir_parts[::-1].index("src")
            unit_root = code_root.joinpath(*rel_dir_parts[: src_idx + 1])

        if old_pkg and old_pkg != new_pkg:
            cand_list = unit_pkg_maps.setdefault(unit_root, {}).setdefault(old_pkg, [])
            if new_pkg not in cand_list:
                cand_list.append(new_pkg)
            # For multi-root projects like Assignment_1/src + Assignment_1/test, also expose src/
            # mappings at Assignment_1 so sibling test/ files resolve imports from src/.
            if (
                unit_root != code_root
                and unit_root.name.lower() in {"src", "test", "tests"}
                and (code_root in unit_root.parent.parents or unit_root.parent == code_root)
            ):
                p_list = unit_pkg_maps.setdefault(unit_root.parent, {}).setdefault(old_pkg, [])
                if new_pkg not in p_list:
                    if unit_root.name.lower() == "src":
                        p_list.insert(0, new_pkg)
                    else:
                        p_list.append(new_pkg)

        file_records.append(
            {
                "path": fp,
                "text": raw_text,
                "pkg_span": pkg_span,
                "old_pkg": old_pkg,
                "new_pkg": new_pkg,
                "unit_root": unit_root,
            }
        )

    # Pass 2: Rewrite package declaration (hoisting above leading /** Javadoc */ if misplaced) & unit-local imports
    for rec in file_records:
        fp: Path = rec["path"]
        text: str = rec["text"]
        new_pkg: str = rec["new_pkg"]
        pkg_span = rec["pkg_span"]
        eol = "\r\n" if "\r\n" in text else "\n"
        updated_text = text

        expected_stmt = f"package {new_pkg};"
        if pkg_span is not None:
            s_idx, e_idx, _old = pkg_span
            before_pkg = updated_text[:s_idx]
            # Check if a `/** ... */` Javadoc comment was placed above `package ...;`
            if "/**" in before_pkg and _strip_java_comments_keep_len(before_pkg).strip() == "":
                # Remove the misplaced package line (and trailing newline) and re-insert cleanly above Javadoc
                cut_end = e_idx
                while cut_end < len(updated_text) and updated_text[cut_end] in " \t":
                    cut_end += 1
                if cut_end < len(updated_text) and updated_text[cut_end] == "\r":
                    cut_end += 1
                if cut_end < len(updated_text) and updated_text[cut_end] == "\n":
                    cut_end += 1
                without_pkg = updated_text[:s_idx].rstrip(" \t") + updated_text[cut_end:]
                ins = _find_java_insert_offset(without_pkg)
                prefix = without_pkg[:ins]
                suffix = without_pkg[ins:].lstrip("\r\n")
                sep_before = "" if (not prefix or prefix.endswith("\n") or prefix == "\ufeff") else eol
                updated_text = prefix + sep_before + expected_stmt + eol + eol + suffix
            elif updated_text[s_idx:e_idx] != expected_stmt:
                updated_text = updated_text[:s_idx] + expected_stmt + updated_text[e_idx:]
        else:
            ins = _find_java_insert_offset(updated_text)
            prefix = updated_text[:ins]
            suffix = updated_text[ins:]
            sep_before = "" if (not prefix or prefix.endswith("\n") or prefix == "\ufeff") else eol
            sep_after = (eol + eol) if suffix and not suffix.startswith(("\r", "\n")) else eol
            updated_text = prefix + sep_before + expected_stmt + sep_after + suffix

        # 2b. Rewrite internal sibling imports within the same unit root
        local_map: Dict[str, List[str]] = {}
        # Collect mappings from the file's own unit_root (and any parent unit_root up to code_root)
        cur = rec["unit_root"]
        while True:
            if cur in unit_pkg_maps:
                for k, vals in unit_pkg_maps[cur].items():
                    dst = local_map.setdefault(k, [])
                    for v in vals:
                        if v not in dst:
                            dst.append(v)
            if cur == code_root or cur.parent == cur:
                break
            cur = cur.parent

        if local_map:
            # Sort longest old_pkg first so more specific packages match before parent prefixes
            sorted_mappings = sorted(local_map.items(), key=lambda kv: -len(kv[0]))
            masked = _strip_java_comments_keep_len(updated_text)
            edits: List[Tuple[int, int, str]] = []
            for m in re.finditer(r"(?<![A-Za-z0-9_])import\s+(static\s+)?([A-Za-z_][A-Za-z0-9_.]*(?:\.\*)?)\s*;", masked):
                is_static = m.group(1) or ""
                imp_target = m.group(2)
                for old_p, new_p_cands in sorted_mappings:
                    if any(imp_target.startswith(np + ".") or imp_target == np for np in new_p_cands):
                        break
                    if imp_target.startswith(old_p + "."):
                        tail = imp_target[len(old_p) + 1 :]
                        first_seg = tail.split(".", 1)[0]
                        chosen_np = new_p_cands[0]
                        if first_seg and first_seg != "*":
                            for cand_np in new_p_cands:
                                if first_seg in pkg_stems.get(cand_np, ()):
                                    chosen_np = cand_np
                                    break
                        rewritten = chosen_np + imp_target[len(old_p) :]
                        edits.append((m.start(), m.end(), f"import {is_static}{rewritten};"))
                        report["imports_updated"] += 1
                        break
            if edits:
                for s_i, e_i, rep_s in reversed(edits):
                    updated_text = updated_text[:s_i] + rep_s + updated_text[e_i:]

        if updated_text != text:
            try:
                fp.write_text(updated_text, encoding="utf-8")
                report["updated"] += 1
            except OSError:
                pass

    return report


def safe_dest_path(dest: Path, max_len: int = 235) -> Path:
    """Prevent Windows MAX_PATH failures by trimming overly long filenames while preserving extension."""
    s = str(dest)
    if len(s) <= max_len:
        return dest
    parent_s = str(dest.parent)
    suffix = dest.suffix
    digest = hashlib.sha1(dest.name.encode("utf-8", "ignore")).hexdigest()[:6]
    avail = max(12, max_len - len(parent_s) - 1 - len(suffix) - 7)
    trimmed = dest.stem[:avail].rstrip(" ._-") or "file"
    return dest.parent / f"{trimmed}_{digest}{suffix}"


DEFAULT_CONFIG = {
    "school_id": "",
    "custom_exam_url": "",
    "platform": "auto",
    "canvas_url": "",
    "username": "",
    "password": "",
    "download_dir": "",
    "intake_year": 2025,
    "auto_login": True,
    "theme": "light",
    "lang": "en",
    "export_markdown": True,
    "export_study_pack": True,
    "concurrency": 3,
    "max_file_size_mb": 0,
    "layout_preset": "smart",
    "custom_layout": dict(DEFAULT_CUSTOM_LAYOUT),
    "saved_profiles": [],
}

CODE_EXTENSIONS = {
    ".java", ".py", ".pyw", ".ipynb", ".c", ".cpp", ".cc", ".cxx", ".h", ".hpp",
    ".cs", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".html", ".htm", ".css",
    ".scss", ".sass", ".less", ".sql", ".r", ".rmd", ".m", ".go", ".rs", ".php",
    ".rb", ".kt", ".kts", ".swift", ".scala", ".pl", ".sh", ".bash", ".zsh",
    ".ps1", ".bat", ".cmd", ".asm", ".s", ".v", ".sv", ".vhd", ".vhdl",
    ".dart", ".lua", ".hs", ".ml", ".ex", ".exs", ".erl", ".clj", ".groovy",
    ".gradle", ".cmake", ".makefile", ".dockerfile", ".xml", ".json", ".yaml",
    ".yml", ".toml", ".ini", ".cfg", ".properties", ".jsp", ".vue", ".svelte",
}

DOC_EXTENSIONS = {
    ".pdf", ".ppt", ".pptx", ".pps", ".ppsx", ".key", ".doc", ".docx", ".pages",
    ".odt", ".odp", ".rtf", ".txt", ".md", ".xls", ".xlsx", ".csv", ".epub",
}

ZIP_LIKE_EXTENSIONS = {".zip", ".jar", ".war", ".ear", ".whl", ".apk", ".xpi"}
TAR_EXTENSIONS = {".tar", ".tgz", ".tbz", ".tbz2", ".txz", ".tzst"}
SINGLE_COMPRESSED_EXTENSIONS = {".gz", ".bz2", ".xz", ".zst"}
EXTERNAL_ARCHIVE_EXTENSIONS = {".7z", ".rar", ".cab", ".iso", ".lz4", ".cpio"}
ARCHIVE_EXTENSIONS = (
    ZIP_LIKE_EXTENSIONS
    | TAR_EXTENSIONS
    | SINGLE_COMPRESSED_EXTENSIONS
    | EXTERNAL_ARCHIVE_EXTENSIONS
)

# Structural folder names that should NOT be stripped when unwrapping single-child archive wrappers
STRUCTURAL_DIR_NAMES = {
    "src", "lib", "libs", "test", "tests", "bin", "out", "build", "dist",
    "resources", "res", "docs", "doc", "data", "assets", "include", "scripts",
    "meta-inf", "web-inf", "hk", "com", "org", "edu", "net", "java", "main",
    ".idea", ".vscode", ".git",
}


def is_archive_filename(filename: str) -> bool:
    low = (filename or "").lower()
    for compound in (".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst"):
        if low.endswith(compound):
            return True
    return Path(low).suffix in ARCHIVE_EXTENSIONS


def archive_stem(filename: str) -> str:
    name = filename or ""
    low = name.lower()
    for compound in (".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst"):
        if low.endswith(compound):
            return sanitize_filename(name[: -len(compound)])
    return sanitize_filename(Path(name).stem)

CATEGORIES = [
    "Course Info & Syllabus",
    "Lecture Notes",
    "Lab Notes",
    "Tutorial Notes",
    "Assignments",
    "Revision & Exam Papers",
    "Code",
    "Other Materials",
]

# Existing subfolder aliases to reuse if already present in an existing course folder
SUBFOLDER_ALIASES: Dict[str, List[str]] = {
    "Course Info & Syllabus": ["Course Info & Syllabus", "Course Info", "Syllabus", "Course Outline"],
    "Lecture Notes": ["Lecture Notes", "Lecture notes", "Lectures", "Slides"],
    "Lab Notes": ["Lab Notes", "Lab notes", "Labs"],
    "Tutorial Notes": ["Tutorial Notes", "Tutorial notes", "Tutorials", "Tutorial"],
    "Assignments": ["Assignments", "Assignment"],
    "Revision & Exam Papers": [
        "Revision & Exam Papers",
        "Exam Papers",
        "Exam papers",
        "Exams",
        "Revision",
    ],
    "Past Papers": ["Past Papers", "Past papers", "past papers"],
    "Code": ["Code", "Codes", "Source Code"],
    "Other Materials": ["Other Materials", "Others", "Other", "Reference"],
}

# Multi-IDE redundant file & directory cleanup rules
IDE_REDUNDANT_DIRS_ALWAYS = {
    ".idea",
    ".vscode",
    ".vs",
    ".settings",
    ".metadata",
    ".gradle",
    ".kotlin",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".ipynb_checkpoints",
    "node_modules",
    ".venv",
    "venv",
    "__macosx",
}

# Output/build folders only removed after verifying zero source/doc/resource files sit inside
IDE_BUILD_OUTPUT_DIRS = {
    "out",
    "bin",
    "obj",
    "target",
    "debug",
    "release",
    "x64",
    "x86",
}

IDE_REDUNDANT_FILE_NAMES = {
    ".classpath",
    ".project",
    ".ds_store",
    "thumbs.db",
    "desktop.ini",
}

IDE_REDUNDANT_FILE_EXTS = {
    ".iml",
    ".ipr",
    ".iws",
    ".code-workspace",
    ".suo",
    ".user",
    ".ncb",
    ".sdf",
    ".opensdf",
    ".pdb",
    ".ilk",
    ".idb",
    ".class",
    ".pyc",
    ".pyo",
}

# Protected extensions: if any candidate build directory contains these, skip deleting that directory
PROTECTED_CONTENT_EXTS = (
    CODE_EXTENSIONS
    | DOC_EXTENSIONS
    | {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".mp4", ".mp3", ".wav", ".db", ".sqlite"}
)

CONSOLIDATED_CODE_GITIGNORE = """# Consolidated IDE & Build Artifacts (Auto-generated)
# IntelliJ IDEA / JetBrains
.idea/
out/
*.iml
*.ipr
*.iws
cmake-build-*/
.gradle/
.kotlin/

# VS Code
.vscode/
*.code-workspace

# Eclipse / NetBeans
.settings/
.classpath
.project
.metadata/
nbproject/private/
bin/

# Visual Studio (C++ / C#)
.vs/
*.suo
*.user
*.ncb
*.sdf
*.opensdf
obj/
Debug/
Release/
x64/
x86/

# Python / Jupyter / Node / Java / Rust
__pycache__/
*.py[cod]
.pytest_cache/
.mypy_cache/
.ruff_cache/
.ipynb_checkpoints/
.venv/
venv/
node_modules/
target/
*.class

# OS Junk
.DS_Store
._*
Thumbs.db
desktop.ini
"""


def _norm_tokens(text: str) -> str:
    """Normalize separators (_, -, /, ., brackets) into spaces so word boundaries match cleanly."""
    s = re.sub(r"[_\-./\\()\[\]]+", " ", (text or "").lower())
    return re.sub(r"\s+", " ", s).strip()


def _dir_contains_protected_files(directory: Path) -> bool:
    """Return True if directory contains source code, documents, or user resources that must not be harmed."""
    for child in directory.rglob("*"):
        if child.is_file():
            ext = child.suffix.lower()
            name_l = child.name.lower()
            if name_l in IDE_REDUNDANT_FILE_NAMES or ext in IDE_REDUNDANT_FILE_EXTS or name_l.startswith("._"):
                continue
            if ext in PROTECTED_CONTENT_EXTS:
                return True
    return False


def clean_ide_artifacts(
    root_dir: Path,
    dry_run: bool = False,
    write_root_gitignore: bool = False,
) -> dict:
    """
    Scan and (unless dry_run=True) recursively remove redundant IDE metadata, build outputs,
    and nested .gitignore files across subdirectories while protecting all src/, source code,
    resources, docs, and lib/ dependencies.
    """
    root = Path(root_dir).resolve()
    report = {
        "root": str(root),
        "dry_run": dry_run,
        "deleted_dirs": [],
        "deleted_files": [],
        "protected_skips": [],
        "safe": True,
    }
    if not root.exists():
        return report

    dir_candidates: List[Path] = []
    file_candidates: List[Path] = []

    for current_str, dirnames, filenames in os.walk(root):
        current = Path(current_str)
        is_root = (current == root)

        # Evaluate subdirectories first and prune ones marked for removal
        keep_dirs: List[str] = []
        for dname in dirnames:
            dpath = current / dname
            dl = dname.lower()

            # Check JetBrains/CMake/IDE-specific directories
            is_always_ide = (
                dl in IDE_REDUNDANT_DIRS_ALWAYS
                or dl.startswith("cmake-build-")
                or (dl == "private" and current.name.lower() == "nbproject")
            )
            is_build_out = dl in IDE_BUILD_OUTPUT_DIRS

            if is_always_ide:
                # Preserve consolidated root `.vscode/settings.json` (only delete nested `.vscode` inside subdirectories)
                if is_root and dl == ".vscode" and (dpath / "settings.json").is_file():
                    keep_dirs.append(dname)
                    continue
                # Extra safety: never remove if user source/docs somehow live inside (except .idea/.vscode/.vs caches)
                if dl not in {".idea", ".vscode", ".vs", "__pycache__", ".ipynb_checkpoints", "__macosx", ".pytest_cache", ".mypy_cache", ".ruff_cache"}:
                    if _dir_contains_protected_files(dpath):
                        report["protected_skips"].append(str(dpath))
                        keep_dirs.append(dname)
                        continue
                dir_candidates.append(dpath)
                continue

            if is_build_out:
                if _dir_contains_protected_files(dpath):
                    report["protected_skips"].append(str(dpath))
                    keep_dirs.append(dname)
                    continue
                dir_candidates.append(dpath)
                continue

            keep_dirs.append(dname)

        dirnames[:] = keep_dirs

        # Evaluate redundant files in surviving directories
        for fname in filenames:
            fpath = current / fname
            fl = fname.lower()
            ext = fpath.suffix.lower()
            if (
                fl in IDE_REDUNDANT_FILE_NAMES
                or ext in IDE_REDUNDANT_FILE_EXTS
                or fl.startswith("._")
                or (fl == ".gitignore" and not is_root)
            ):
                file_candidates.append(fpath)

    # Final safety verification: confirm zero protected source/doc files exist in any candidate
    for fpath in file_candidates:
        if fpath.suffix.lower() in (CODE_EXTENSIONS | DOC_EXTENSIONS) and fpath.name.lower() != ".gitignore" and fpath.suffix.lower() not in IDE_REDUNDANT_FILE_EXTS:
            report["safe"] = False
            report["protected_skips"].append(str(fpath))

    report["deleted_dirs"] = [str(p) for p in dir_candidates]
    report["deleted_files"] = [str(p) for p in file_candidates]

    if not dry_run:
        for dpath in dir_candidates:
            shutil.rmtree(dpath, ignore_errors=True)
        for fpath in file_candidates:
            try:
                fpath.unlink(missing_ok=True)
            except Exception:
                pass
        if write_root_gitignore:
            gi_path = root / ".gitignore"
            gi_path.write_text(CONSOLIDATED_CODE_GITIGNORE, encoding="utf-8")

    return report


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                cfg.update(data)
        except Exception:
            pass
    cfg["download_dir"] = ensure_accessible_download_dir(cfg.get("download_dir", ""))
    return cfg


def save_config(cfg: dict) -> None:
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
    except Exception:
        pass


def send_to_recycle_bin(path: Path) -> bool:
    """Move a file or directory to the Windows Recycle Bin using SHFileOperationW."""
    target = str(Path(path).resolve())
    if not os.path.exists(target):
        return False

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_ushort),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE = 0x0003
    FOF_SILENT = 0x0004
    FOF_NOCONFIRMATION = 0x0010
    FOF_ALLOWUNDO = 0x0040
    FOF_NOERRORUI = 0x0400

    op = SHFILEOPSTRUCTW()
    op.hwnd = None
    op.wFunc = FO_DELETE
    op.pFrom = target + "\0\0"
    op.pTo = None
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI

    res = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    return res == 0 and not op.fAnyOperationsAborted


def _ics_escape(text: str) -> str:
    s = (text or "").replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    s = s.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "")
    return s


def _parse_iso_to_ics_utc(raw_iso: str) -> Optional[str]:
    """Convert ISO-8601 timestamp (e.g. '2026-03-15T15:59:00Z' or '+08:00') to UTC YYYYMMDDTHHMMSSZ."""
    s = (raw_iso or "").strip()
    if not s:
        return None
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?", s)
    if not m:
        return None
    yr, mo, dy = int(m.group(1)), int(m.group(2)), int(m.group(3))
    hh = int(m.group(4) or 23)
    mm = int(m.group(5) or 59)
    ss = int(m.group(6) or 0)
    return f"{yr:04d}{mo:02d}{dy:02d}T{hh:02d}{mm:02d}{ss:02d}Z"


def build_deadlines_ics(deadlines: List[dict], cal_name: str = "Course Deadlines") -> str:
    """Build a standards-compliant RFC 5545 .ics calendar file from course deadlines."""
    now_stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//CourseVault//Multi-LMS Course Materials Manager v4.0//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        f"X-WR-CALNAME:{_ics_escape(cal_name)}",
    ]
    for dl in deadlines:
        dt_utc = _parse_iso_to_ics_utc(dl.get("due_at") or "")
        if not dt_utc:
            continue
        code = (dl.get("course_code") or "").strip()
        title = (dl.get("title") or "Deadline").strip()
        summary = f"[{code}] {title}" if code else title
        uid = re.sub(r"[^A-Za-z0-9._@-]", "_", str(dl.get("uid") or f"{code}-{title}-{dt_utc}")) + "@study-archive.local"
        desc_parts = []
        if dl.get("course_name"):
            desc_parts.append(f"Course: {dl['course_name']}")
        if dl.get("kind"):
            desc_parts.append(f"Type: {dl['kind']}")
        if dl.get("points") is not None:
            desc_parts.append(f"Points: {dl['points']}")
        if dl.get("description"):
            desc_parts.append(dl["description"])
        desc_text = "\n".join(desc_parts)
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{uid}",
                f"DTSTAMP:{now_stamp}",
                f"DTSTART:{dt_utc}",
                f"DTEND:{dt_utc}",
                f"SUMMARY:{_ics_escape(summary)}",
            ]
        )
        if desc_text:
            lines.append(f"DESCRIPTION:{_ics_escape(desc_text)}")
        if dl.get("url"):
            lines.append(f"URL:{dl['url']}")
        lines.extend(
            [
                "BEGIN:VALARM",
                "ACTION:DISPLAY",
                "TRIGGER:-P1D",
                f"DESCRIPTION:{_ics_escape(summary)} due in 24 hours",
                "END:VALARM",
                "END:VEVENT",
            ]
        )
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


class CourseDownloader:
    """Discovers, classifies, downloads, and organizes materials for LMS courses."""

    def __init__(
        self,
        client: BaseLMSClient,
        base_download_dir: Optional[Path],
        enabled_categories: Optional[Set[str]] = None,
        log: Callable[[str], None] = lambda _: None,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        export_markdown: bool = True,
        export_study_pack: bool = True,
        concurrency: int = 3,
        max_file_size_mb: int = 0,
        layout_preset: str = "smart",
        custom_layout: Optional[dict] = None,
    ):
        self.client = client
        self.base_download_dir = Path(base_download_dir) if base_download_dir and str(base_download_dir).strip() else None
        self.enabled_categories = enabled_categories if enabled_categories is not None else set(CATEGORIES)
        self.log = log
        self.progress_cb = progress_cb
        self.cancel_event = cancel_event or threading.Event()
        self.export_markdown = bool(export_markdown)
        self.export_study_pack = bool(export_study_pack)
        self.concurrency = max(1, min(4, int(concurrency or 1)))
        self.max_file_size_mb = max(0, int(max_file_size_mb or 0))
        self.layout_preset = layout_preset if layout_preset in LAYOUT_PRESETS else "smart"
        self.custom_layout = sanitize_custom_layout(custom_layout)
        self.created_paths: List[Path] = []  # Tracks newly created files/folders
        self._fs_lock = threading.Lock()

    def _is_cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def _use_semester_parent(self) -> bool:
        return self.layout_preset == "custom" and bool(self.custom_layout.get("use_semester_folder"))

    def resolve_course_folder(self, course: CourseInfo) -> Path:
        r"""
        Always reuse an existing folder under the user's Save Folder if one matches
        the course code (e.g., COMP2021 -> 'COMP2021 Object Oriented Programing').
        Otherwise create a clean folder '<SHORT_CODE> <Course Name>' (or '<Sem>/<Course>' when enabled).
        """
        if self.base_download_dir is None:
            raise RuntimeError("Please choose a Save folder before downloading.")
        self.base_download_dir.mkdir(parents=True, exist_ok=True)
        short_upper = course.short_code.upper()
        pattern = re.compile(rf"^{re.escape(short_upper)}(?:$|[\s_\-\.])", re.IGNORECASE)

        search_roots = [self.base_download_dir]
        sem_dir = self.base_download_dir / sanitize_filename(course.semester_code or "Other")
        if self._use_semester_parent() and sem_dir.exists():
            search_roots.insert(0, sem_dir)

        for root in search_roots:
            if not root.exists():
                continue
            existing_matches = [e for e in root.iterdir() if e.is_dir() and pattern.match(e.name)]
            if existing_matches:
                existing_matches.sort(key=lambda p: (-len(p.name), p.name.lower()))
                return existing_matches[0]

        folder_name = sanitize_filename(course.display_name)
        parent = sem_dir if self._use_semester_parent() else self.base_download_dir
        new_folder = parent / folder_name
        if not new_folder.exists():
            new_folder.mkdir(parents=True, exist_ok=True)
            self.created_paths.append(new_folder)
        return new_folder

    def _category_root_name(self, course_dir: Optional[Path], category: str) -> str:
        """Resolve top-level folder name for a category according to active layout_preset."""
        if self.layout_preset == "numbered":
            return NUMBERED_CATEGORY_NAMES.get(category, category)
        if self.layout_preset == "custom":
            custom_map = self.custom_layout.get("category_names") or {}
            mapped = normalize_rel_folder(custom_map.get(category, ""))
            return mapped or category
        if course_dir is not None:
            existing = self._find_existing_subfolder(course_dir, category)
            if existing is not None:
                return existing.name
        return category

    def _extract_module_folder(self, item: MaterialItem) -> str:
        """Derive a clean module/section folder name from LMS item context for 'module' layout."""
        ctx = (item.context or "").strip()
        if ctx:
            parts = [p.strip() for p in re.split(r"\s*/\s*", ctx) if p.strip()]
            # Drop generic Canvas 'course files' root wrapper
            while parts and parts[0].lower() in {"course files", "files", "unfiled", "root"}:
                parts.pop(0)
            if parts:
                return normalize_rel_folder(parts[0]) or "General"
        return normalize_rel_folder(item.category or "General") or "General"

    def _compute_item_rel_folder(
        self,
        item: MaterialItem,
        course_dir: Optional[Path],
        unit_group_counts: Dict[Tuple[str, str], int],
        unit_group_has_archive: Dict[Tuple[str, str], bool],
    ) -> str:
        """
        Compute the relative folder inside course_dir where `item` belongs under the active layout.
        Shared by BOTH preview_course() and download_course() so preview matches disk 100%.
        """
        GROUPABLE_DOC_CATEGORIES = {"Assignments", "Tutorial Notes", "Lab Notes", "Lecture Notes"}
        is_arc = is_archive_filename(item.filename)
        stem = archive_stem(item.filename) if is_arc else sanitize_filename(Path(item.filename).stem)
        preset = self.layout_preset

        if preset == "module":
            mod_name = self._extract_module_folder(item)
            raw_rel = f"{mod_name}/{stem}" if is_arc else mod_name
            return sanitize_code_rel_folder(raw_rel) if item.category == "Code" else normalize_rel_folder(raw_rel)

        cat_name = self._category_root_name(course_dir, item.category)
        keep_num_root = preset == "numbered"

        if preset == "flat":
            if item.category == "Code":
                raw_rel = f"{cat_name}/{stem}" if is_arc else f"{cat_name}/General"
                return sanitize_code_rel_folder(raw_rel, keep_numbered_root=keep_num_root)
            raw_rel = f"{cat_name}/{stem}" if is_arc else cat_name
            return normalize_rel_folder(raw_rel)

        group_units = True if preset in ("smart", "numbered") else bool(self.custom_layout.get("group_units", True))
        split_code = True if preset in ("smart", "numbered") else bool(self.custom_layout.get("split_code_tracks", True))

        if is_arc:
            if item.category == "Code":
                if split_code:
                    track, unit = self.classify_code_subpath(item)
                    return sanitize_code_rel_folder(f"{cat_name}/{track}/{unit}", keep_numbered_root=keep_num_root)
                return sanitize_code_rel_folder(f"{cat_name}/{stem}", keep_numbered_root=keep_num_root)
            if item.category in GROUPABLE_DOC_CATEGORIES and group_units:
                grp = self.extract_unit_group(item, item.category) or stem
                return normalize_rel_folder(f"{cat_name}/{grp}")
            return normalize_rel_folder(f"{cat_name}/{stem}")

        if item.category == "Code":
            if split_code:
                track, unit = self.classify_code_subpath(item)
                return sanitize_code_rel_folder(f"{cat_name}/{track}/{unit}", keep_numbered_root=keep_num_root)
            return sanitize_code_rel_folder(cat_name, keep_numbered_root=keep_num_root)

        if item.category in GROUPABLE_DOC_CATEGORIES and group_units:
            grp = self.extract_unit_group(item, item.category)
            key = (item.category, grp)
            use_grp = bool(grp and (unit_group_counts.get(key, 0) > 1 or unit_group_has_archive.get(key, False)))
            return normalize_rel_folder(f"{cat_name}/{grp}" if use_grp else cat_name)

        return normalize_rel_folder(cat_name)

    def _find_existing_subfolder(self, course_dir: Path, category: str) -> Optional[Path]:
        aliases = SUBFOLDER_ALIASES.get(category, [category])
        alias_lower = {a.lower() for a in aliases}
        if course_dir.exists():
            for entry in course_dir.iterdir():
                if entry.is_dir() and entry.name.lower() in alias_lower:
                    return entry
        return None

    def resolve_subfolder(self, course_dir: Path, category: str) -> Path:
        """Resolve (and create if needed) category subfolder honoring active layout_preset."""
        with self._fs_lock:
            root_rel = self._category_root_name(course_dir, category)
            target = course_dir / Path(*root_rel.split("/")) if root_rel else course_dir
            if not target.exists():
                target.mkdir(parents=True, exist_ok=True)
                self.created_paths.append(target)
            return target

    def discover_materials(self, course: CourseInfo) -> List[MaterialItem]:
        """Delegate material discovery to the active LMS client (Canvas, Blackboard, Moodle, or D2L) and classify each item."""
        items = self.client.discover_materials(course, log=self.log, cancel_event=self.cancel_event)
        for item in items:
            item.category = self.classify_item(item)
        return items

    def classify_item(self, item: MaterialItem) -> str:
        """
        Classify a MaterialItem strictly into one of:
        'Course Info & Syllabus', 'Lecture Notes', 'Lab Notes', 'Tutorial Notes',
        'Assignments', 'Revision & Exam Papers', 'Code', 'Other Materials', or '' (skip).
        """
        fname = item.filename
        ext = Path(fname).suffix.lower()
        name_tok = _norm_tokens(fname)
        ctx_tok = _norm_tokens(item.context or "")
        combined = f"{ctx_tok} {name_tok}".strip()
        is_archive = is_archive_filename(fname)

        # Ignore standalone media/image files
        if ext in {".mp4", ".mov", ".avi", ".mkv", ".mp3", ".wav", ".m4a", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"}:
            return ""

        # 1. Standalone source code files always go to Code
        if ext in CODE_EXTENSIONS:
            return "Code"

        # 2. Revision & Exam Papers (checked before Lecture Notes so Revision / Midterm / Past Papers never pollute lectures)
        exam_rev_re = (
            r"\b(exam|exams|midterm|mid term|final exam|final paper|past paper|pastpaper|"
            r"sample paper|sample exam|mock exam|mock paper|mock test|specimen paper|"
            r"test paper|quiz paper|exam paper|revision|exam review|review sheet|review slides|"
            r"formula sheet|cheat sheet|practice exam|practice test)\b"
        )
        if re.search(exam_rev_re, combined):
            if ext in DOC_EXTENSIONS or is_archive:
                return "Revision & Exam Papers"

        # 3. Assignments (Canvas Assignments source, or assignment / homework / project keywords)
        asgn_re = (
            r"\b(assignment\s*\d*|assignments|asgn\s*\d*|homework\s*\d*|hw\s*\d+|"
            r"coursework\s*\d*|cw\s*\d+|group\s*project|mini\s*project|course\s*project|"
            r"project\s*description|problem\s*set|pset)\b"
        )
        if item.source == "assignment":
            if ext in DOC_EXTENSIONS or is_archive:
                return "Assignments"

        if re.search(asgn_re, name_tok) or (item.source != "module" and re.search(asgn_re, ctx_tok)):
            # Lab/code solution archives like Assignment1Solution.zip go to Code/Assignment/
            if is_archive and ("lab" in ctx_tok or "code" in name_tok or "solution" in name_tok):
                return "Code"
            if ext in DOC_EXTENSIONS or is_archive:
                return "Assignments"

        # 4. Remaining archives (.zip, .jar, .tar.gz, .7z, .rar, etc.) -> provisionally Code;
        # verified by actual extracted contents during download
        if is_archive:
            return "Code"

        if ext not in DOC_EXTENSIONS:
            return ""

        # 5. Explicit Lecture00 / Lecture N in filename -> always Lecture Notes (e.g., Lecture00 Course Info.pdf)
        if re.search(r"\b(?:lecture|lec)\s*0*\d+\b", name_tok) and not re.search(r"\b(lab|tutorial|tut)\b", name_tok):
            return "Lecture Notes"

        # 6. Course Info & Syllabus (Subject Description Form, Syllabus, Outline, Rubric, Timetable, Welcome)
        info_re = (
            r"\b(subject description|sdf|syllabus|course outline|outline|course info|course information|"
            r"subject info|timetable|assessment scheme|grading rubric|rubric|honour declaration|"
            r"honor declaration|academic integrity|reading list|welcome)\b"
        )
        if item.source == "syllabus" or re.search(info_re, name_tok) or re.search(r"\b(subject description|sdf|syllabus|course outline)\b", ctx_tok):
            return "Course Info & Syllabus"

        # 7. Tutorial Notes (checked before Lecture Notes so Tut_08_slides.pptx goes to Tutorial Notes)
        if re.search(r"\b(tutorial\s*\d*|tutorials|tut\s*\d*|tute\s*\d*)\b", combined):
            # If filename explicitly says labN (e.g. COMP2011 Tutorial 1 / lab1.pdf), prefer Lab Notes
            if re.search(r"\blab\s*\d+\b", name_tok):
                return "Lab Notes"
            return "Tutorial Notes"

        # 8. Lab Notes
        if re.search(r"\b(lab\s*\d*|labs|laboratory|workshop|practical)\b", combined):
            return "Lab Notes"

        # 9. Lecture Notes (strict: explicit lecture/slide/chapter/L01 markers only)
        if re.search(
            r"\b(lecture\s*\d*|lectures|lec\s*\d*|l0*\d+|slide|slides|chapter\s*\d*|ch\s*\d+)\b",
            combined,
        ) or re.search(r"\b(week\s*\d+)\b", ctx_tok):
            return "Lecture Notes"

        # 10. Clean catch-all: Other Materials (so Lecture Notes is never polluted with unknown PDFs)
        return "Other Materials"

    def extract_assignment_group(self, item: MaterialItem) -> str:
        """Extract canonical assignment folder name (e.g., 'Assignment 1', 'Assignment 2', 'Group Project')."""
        name_tok = _norm_tokens(item.filename)
        ctx_tok = _norm_tokens(item.context or "")
        for text in (name_tok, ctx_tok):
            if re.search(r"\b(group\s*project|mini\s*project|course\s*project|sampleproject|project)\b", text):
                return "Group Project"
            m = re.search(r"\b(?:assignment|asgn|homework|hw|coursework|cw|problem\s*set|pset)\s*0*(\d+)(?!\d)", text)
            if m:
                return f"Assignment {int(m.group(1))}"
            m_short = re.search(r"\ba0*(\d+)(?!\d)", text)
            if m_short and (item.source == "assignment" or "assignment" in ctx_tok):
                return f"Assignment {int(m_short.group(1))}"
        if item.source == "assignment" and item.context:
            return sanitize_filename(item.context)
        return ""

    def extract_unit_group(self, item: MaterialItem, category: str) -> str:
        """
        Extract canonical unit subfolder name for a category so multi-file items from the same
        Lecture / Lab / Tutorial / Assignment are grouped into their own subfolder
        (e.g., 'Tutorial 2', 'Lab 3', 'Lecture 10', 'Assignment 1', 'Group Project').
        """
        if category == "Assignments":
            return self.extract_assignment_group(item)

        name_tok = _norm_tokens(item.filename)
        ctx_tok = _norm_tokens(item.context or "")

        def _find_numbered(prefix_re: str, label: str) -> str:
            for txt, raw in ((name_tok, item.filename), (ctx_tok, item.context or "")):
                m_pair = re.search(rf"\b(?:{prefix_re})\s*0*(\d+)\s*(?:and|&|to)\s*0*(\d+)(?!\d)", txt)
                if m_pair:
                    return f"{label} {int(m_pair.group(1))} & {int(m_pair.group(2))}"
                m_slash = re.search(rf"\b(?:{prefix_re})\s*0*(\d+)\s*/\s*0*(\d+)(?!\d)", raw.lower())
                if m_slash:
                    return f"{label} {int(m_slash.group(1))} & {int(m_slash.group(2))}"
                m_one = re.search(rf"\b(?:{prefix_re})\s*0*(\d+)(?!\d)", txt)
                if m_one:
                    return f"{label} {int(m_one.group(1))}"
            return ""

        if category == "Tutorial Notes":
            return _find_numbered(r"tutorial|tut|tute", "Tutorial")
        if category == "Lab Notes":
            return _find_numbered(r"lab|laboratory|workshop|practical", "Lab")
        if category == "Lecture Notes":
            return _find_numbered(r"lecture|lec|l", "Lecture") or _find_numbered(r"week", "Week")
        return ""

    def classify_code_subpath(self, item: MaterialItem) -> Tuple[str, str]:
        """
        Divide Code into package-legal, space-free (track, unit_folder):
        - track in {'Lecture', 'Lab', 'Tutorial', 'Assignment', 'Other'}
        - unit_folder e.g. 'Lecture_3', 'Lecture_7_8', 'Lab_7', 'Tutorial_5', 'Assignment_1', 'Group_Project'
        """
        name_tok = _norm_tokens(item.filename)
        ctx_tok = _norm_tokens(item.context or "")
        combined = f"{name_tok} {ctx_tok}".strip()
        stem = sanitize_code_package_segment(
            archive_stem(item.filename) if is_archive_filename(item.filename) else Path(item.filename).stem
        )

        def _numbered(prefix_re: str, label: str) -> Optional[str]:
            for txt in (name_tok, ctx_tok):
                # Pair / range like Lecture7and8Code, Lecture 7/8, Lecture 10-11
                m_pair = re.search(rf"\b(?:{prefix_re})\s*0*(\d+)\s*(?:and|&|to)\s*0*(\d+)(?!\d)", txt)
                if m_pair:
                    return f"{label}_{int(m_pair.group(1))}_{int(m_pair.group(2))}"
                # Slash range in raw context like "Lecture 7/8" or "Lecture 10/11"
                raw_txt = (item.filename if txt is name_tok else item.context or "").lower()
                m_slash = re.search(rf"\b(?:{prefix_re})\s*0*(\d+)\s*/\s*0*(\d+)(?!\d)", raw_txt)
                if m_slash:
                    return f"{label}_{int(m_slash.group(1))}_{int(m_slash.group(2))}"
                m_one = re.search(rf"\b(?:{prefix_re})\s*0*(\d+)(?!\d)", txt)
                if m_one:
                    return f"{label}_{int(m_one.group(1))}"
            return None

        # 1. Assignment / Homework / Project code
        asgn_group = self.extract_assignment_group(item)
        if item.source == "assignment" or asgn_group:
            return ("Assignment", sanitize_code_package_segment(asgn_group) if asgn_group else stem)

        # 2. Lab code (strictly separated from Tutorial!)
        if re.search(r"\b(lab\s*\d*|labs|laboratory|workshop|practical)", name_tok) or (
            re.search(r"\b(lab\s*\d*|labs|laboratory)", ctx_tok)
            and not re.search(r"\b(tutorial|tut)", name_tok)
        ):
            unit = _numbered(r"lab|laboratory|workshop", "Lab")
            return ("Lab", unit or stem)

        # 3. Tutorial code (strictly separated from Lab!)
        if re.search(r"\b(tutorial\s*\d*|tutorials|tut\s*\d*|tute\s*\d*)", combined):
            unit = _numbered(r"tutorial|tut|tute", "Tutorial")
            return ("Tutorial", unit or stem)

        # 4. Lecture code
        if re.search(r"\b(lecture\s*\d*|lectures|lec\s*\d*|l0*\d+|week\s*\d+|chapter\s*\d+)", combined):
            unit = _numbered(r"lecture|lec|l", "Lecture") or _numbered(r"week", "Week")
            return ("Lecture", unit or stem)

        return ("Other", stem)

    def _dir_contains_code(self, root_dir: Path) -> bool:
        for p in root_dir.rglob("*"):
            if not p.is_file():
                continue
            rel_parts = [part.lower() for part in p.relative_to(root_dir).parts]
            if any(part in ("__macosx", ".idea", "out", "bin", "lib", "libs") for part in rel_parts):
                continue
            if p.suffix.lower() in CODE_EXTENSIONS:
                return True
        return False

    def _clean_junk_entries(self, root_dir: Path) -> None:
        for p in sorted(root_dir.rglob("*"), key=lambda x: len(x.parts), reverse=True):
            name = p.name
            if name == "__MACOSX" or name == ".DS_Store" or name.startswith("._"):
                try:
                    if p.is_dir():
                        shutil.rmtree(p, ignore_errors=True)
                    else:
                        p.unlink(missing_ok=True)
                except Exception:
                    pass

    def _unwrap_single_wrappers(self, root_dir: Path) -> Path:
        """Unwrap redundant single-directory nesting (e.g., Assignment2/Assignment2/ -> content)."""
        current = root_dir
        for _ in range(5):
            entries = [e for e in current.iterdir() if e.name not in ("__MACOSX", ".DS_Store")]
            if len(entries) == 1 and entries[0].is_dir():
                only_dir = entries[0]
                if only_dir.name.lower() in STRUCTURAL_DIR_NAMES:
                    break
                current = only_dir
            else:
                break
        return current

    def _extract_to_staging(self, archive_path: Path, staging_dir: Path) -> bool:
        """Extract any supported archive format (.zip, .jar, .tar.*, .gz, .bz2, .xz, .7z, .rar, etc.)."""
        staging_dir.mkdir(parents=True, exist_ok=True)
        low = archive_path.name.lower()
        ext = archive_path.suffix.lower()

        # 1. ZIP / JAR / WAR / EAR / WHL / APK
        if ext in ZIP_LIKE_EXTENSIONS or zipfile.is_zipfile(archive_path):
            try:
                staging_resolved = staging_dir.resolve()
                with zipfile.ZipFile(archive_path, "r") as zf:
                    for info in zf.infolist():
                        parts = [p for p in Path(info.filename).parts if p not in ("", ".", "..")]
                        if not parts:
                            continue
                        if any(p == "__MACOSX" or p == ".DS_Store" or p.startswith("._") for p in parts):
                            continue
                        if info.is_dir():
                            continue
                        safe_rel = Path(*[sanitize_filename(p, allow_leading_dot=True) for p in parts])
                        target = (staging_dir / safe_rel).resolve()
                        if staging_resolved not in target.parents and target != staging_resolved:
                            continue
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(info, "r") as src, open(target, "wb") as dst:
                            shutil.copyfileobj(src, dst)
                return True
            except Exception:
                pass

        # 2. TAR / TAR.GZ / TGZ / TAR.BZ2 / TBZ2 / TAR.XZ / TXZ
        is_tar = (
            ext in TAR_EXTENSIONS
            or any(low.endswith(s) for s in (".tar.gz", ".tar.bz2", ".tar.xz"))
        )
        if is_tar:
            try:
                staging_resolved = staging_dir.resolve()
                with tarfile.open(archive_path, "r:*") as tf:
                    for member in tf.getmembers():
                        if not member.isfile():
                            continue
                        parts = [p for p in Path(member.name).parts if p not in ("", ".", "..")]
                        if not parts:
                            continue
                        if any(p == "__MACOSX" or p == ".DS_Store" or p.startswith("._") for p in parts):
                            continue
                        safe_rel = Path(*[sanitize_filename(p, allow_leading_dot=True) for p in parts])
                        target = (staging_dir / safe_rel).resolve()
                        if staging_resolved not in target.parents and target != staging_resolved:
                            continue
                        target.parent.mkdir(parents=True, exist_ok=True)
                        src = tf.extractfile(member)
                        if src is not None:
                            with src, open(target, "wb") as dst:
                                shutil.copyfileobj(src, dst)
                return True
            except Exception:
                pass

        # 3. Single-file compressed (.gz, .bz2, .xz)
        if ext in {".gz", ".bz2", ".xz"} and not is_tar:
            try:
                out_name = sanitize_filename(archive_path.stem, allow_leading_dot=True)
                out_file = staging_dir / out_name
                opener_fn = {".gz": gzip.open, ".bz2": bz2.open, ".xz": lzma.open}[ext]
                with opener_fn(archive_path, "rb") as src, open(out_file, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                return True
            except Exception:
                pass

        # 4. System bsdtar (Windows built-in libarchive: supports .7z, .rar, .zst, .cab, .iso, etc.)
        tar_exe = shutil.which("tar")
        if tar_exe:
            try:
                res = subprocess.run(
                    [tar_exe, "-xf", str(archive_path), "-C", str(staging_dir)],
                    capture_output=True,
                    timeout=120,
                    check=False,
                )
                if res.returncode == 0 and any(staging_dir.iterdir()):
                    return True
            except Exception:
                pass

        # 5. Optional 7-Zip fallback if installed
        seven_zip = shutil.which("7z") or (
            r"C:\Program Files\7-Zip\7z.exe" if Path(r"C:\Program Files\7-Zip\7z.exe").exists() else None
        )
        if seven_zip:
            try:
                res = subprocess.run(
                    [seven_zip, "x", "-y", f"-o{staging_dir}", str(archive_path)],
                    capture_output=True,
                    timeout=120,
                    check=False,
                )
                if res.returncode == 0 and any(staging_dir.iterdir()):
                    return True
            except Exception:
                pass

        return False

    def _decompose_nested_archives(self, root_dir: Path, depth: int = 0) -> None:
        """Recursively extract nested archives inside extracted folders (preserving Java lib/*.jar dependencies)."""
        if depth >= 2:
            return
        candidates = [p for p in root_dir.rglob("*") if p.is_file() and is_archive_filename(p.name)]
        for arc in candidates:
            ext = arc.suffix.lower()
            # Keep library dependency .jar files inside lib/libs/dependencies intact so Java projects remain runnable
            if ext in {".jar", ".war", ".ear"}:
                parent_names = {part.lower() for part in arc.relative_to(root_dir).parts[:-1]}
                if parent_names & {"lib", "libs", "dependencies", "target", "out", "build"}:
                    continue
            sub_dest = arc.parent / archive_stem(arc.name)
            with tempfile.TemporaryDirectory() as tmp:
                tmp_stage = Path(tmp) / "stage"
                if self._extract_to_staging(arc, tmp_stage):
                    self._clean_junk_entries(tmp_stage)
                    unwrapped = self._unwrap_single_wrappers(tmp_stage)
                    if any(unwrapped.iterdir()):
                        sub_dest.mkdir(parents=True, exist_ok=True)
                        self._copy_tree_contents(unwrapped, sub_dest)
                        try:
                            arc.unlink()
                        except Exception:
                            pass
                        self._decompose_nested_archives(sub_dest, depth=depth + 1)

    def _sanitize_extracted_code_tree(self, root_dir: Path) -> None:
        """
        Walk an extracted Code archive bottom-up, applying language-aware path sanitization
        while protecting self-managed build projects and syncing C/C++ #include headers.
        """
        _sanitize_code_tree_paths(root_dir)

    def _copy_tree_contents(self, src_dir: Path, dest_dir: Path) -> int:
        copied = 0
        dest_dir.mkdir(parents=True, exist_ok=True)
        for item in src_dir.rglob("*"):
            rel = item.relative_to(src_dir)
            target = dest_dir / rel
            if item.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                if not target.exists():
                    shutil.copy2(item, target)
                    copied += 1
        return copied

    def _reclassify_non_code_archive(self, item: MaterialItem) -> str:
        combined = _norm_tokens(f"{item.context} {item.filename}")
        if re.search(r"\b(exam|midterm|final|past paper|revision|review)\b", combined):
            return "Revision & Exam Papers"
        if re.search(r"\b(assignment|asgn|homework|hw|coursework|project)\b", combined):
            return "Assignments"
        if re.search(r"\b(subject description|sdf|syllabus|course outline)\b", combined):
            return "Course Info & Syllabus"
        if re.search(r"\b(tutorial|tut|tute)\b", combined):
            return "Tutorial Notes"
        if re.search(r"\b(lab|labs|laboratory|workshop|practical)\b", combined):
            return "Lab Notes"
        if re.search(r"\b(lecture|lec|slide|chapter|week)\b", combined):
            return "Lecture Notes"
        return "Other Materials"

    def preview_course(
        self,
        course: CourseInfo,
        cached_items: Optional[List[MaterialItem]] = None,
    ) -> dict:
        """Dry-run scan of a course without creating folders or downloading any bytes."""
        existing_name = (
            find_existing_course_folder_name(self.base_download_dir, course)
            if self.base_download_dir is not None
            else None
        )
        course_dir = (self.base_download_dir / existing_name) if (existing_name and self.base_download_dir) else None

        if cached_items is not None:
            items = cached_items
            for it in items:
                if not it.category:
                    it.category = self.classify_item(it)
        else:
            items = self.discover_materials(course)

        filtered = [it for it in items if it.category and it.category in self.enabled_categories]

        GROUPABLE_DOC_CATEGORIES = {"Assignments", "Tutorial Notes", "Lab Notes", "Lecture Notes"}
        unit_group_counts: Dict[Tuple[str, str], int] = {}
        unit_group_has_archive: Dict[Tuple[str, str], bool] = {}
        for it in filtered:
            if it.category in GROUPABLE_DOC_CATEGORIES:
                grp = self.extract_unit_group(it, it.category)
                if grp:
                    key = (it.category, grp)
                    unit_group_counts[key] = unit_group_counts.get(key, 0) + 1
                    if is_archive_filename(it.filename):
                        unit_group_has_archive[key] = True

        preview_items = []
        total_bytes = 0
        new_bytes = 0
        new_count = 0
        existing_count = 0

        for it in filtered:
            is_arc = is_archive_filename(it.filename)
            is_code_file = (not is_arc) and (
                it.category == "Code" or Path(it.filename).suffix.lower() in CODE_EXTENSIONS
            )
            display_filename = sanitize_code_filename(it.filename) if is_code_file else it.filename
            target_folder = self._compute_item_rel_folder(
                it, course_dir, unit_group_counts, unit_group_has_archive
            )
            exists = False
            if is_arc:
                arc_lbl = sanitize_code_package_segment(archive_stem(it.filename)) if it.category == "Code" else archive_stem(it.filename)
                target_rel = f"{target_folder}/" if target_folder else f"{arc_lbl}/"
                if course_dir is not None and target_folder:
                    cand = course_dir / Path(*target_folder.split("/"))
                    exists = cand.exists() and any(cand.iterdir())
            else:
                target_rel = f"{target_folder}/{display_filename}" if target_folder else display_filename
                if course_dir is not None:
                    dest = (course_dir / Path(*target_folder.split("/")) / display_filename) if target_folder else (course_dir / display_filename)
                    exists = dest.exists() and (it.size == 0 or dest.stat().st_size == it.size)

            sz = int(it.size or 0)
            total_bytes += sz
            if exists:
                existing_count += 1
            else:
                new_count += 1
                new_bytes += sz

            preview_items.append(
                {
                    "file_id": it.file_id,
                    "filename": display_filename,
                    "category": it.category,
                    "target_folder": target_folder,
                    "target_rel": target_rel,
                    "size": sz,
                    "exists": exists,
                    "source": it.source,
                    "context": it.context,
                    "is_archive": is_arc,
                }
            )

        extra_folders = (
            list(self.custom_layout.get("extra_folders") or [])
            if self.layout_preset == "custom"
            else []
        )
        course_folder_preview = existing_name or (
            f"{sanitize_filename(course.semester_code or 'Other')}/{sanitize_filename(course.display_name)}"
            if self._use_semester_parent()
            else sanitize_filename(course.display_name)
        )

        return {
            "course_id": course.course_id,
            "course_name": course.display_name,
            "short_code": course.short_code,
            "semester_code": course.semester_code,
            "existing_folder": existing_name,
            "course_folder_preview": course_folder_preview,
            "layout_preset": self.layout_preset,
            "extra_folders": extra_folders,
            "total_count": len(preview_items),
            "new_count": new_count,
            "existing_count": existing_count,
            "total_bytes": total_bytes,
            "new_bytes": new_bytes,
            "items": preview_items,
            "_raw_items": items,
        }

    def _write_markdown_if_changed(self, dest: Path, content: str, label: str, stats: dict) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        new_bytes = content.encode("utf-8")
        if dest.exists():
            try:
                if dest.read_bytes() == new_bytes:
                    return
            except Exception:
                pass
        dest.write_bytes(new_bytes)
        self.created_paths.append(dest)
        stats["downloaded"] += 1
        stats["bytes_downloaded"] += len(new_bytes)
        self.log(f"  [Markdown] Saved {label}")

    def _export_course_markdown(self, course: CourseInfo, course_dir: Path, stats: dict) -> None:
        """Export Syllabus, Announcements, Assignment Instructions, and Course_Index.md."""
        if self._is_cancelled():
            return
        try:
            notes = self.client.fetch_course_notes(course, cancel_event=self.cancel_event)
        except Exception:
            notes = {}

        if self._is_cancelled():
            return

        # 1. Syllabus
        syl_md = (notes.get("syllabus_md") or "").strip()
        if syl_md and "Course Info & Syllabus" in self.enabled_categories:
            info_dir = self.resolve_subfolder(course_dir, "Course Info & Syllabus")
            doc = f"# {course.display_name} — Syllabus\n\n{syl_md}\n"
            self._write_markdown_if_changed(
                info_dir / "Course_Syllabus.md", doc, f"{info_dir.name}/Course_Syllabus.md", stats
            )

        # 2. Announcements
        anns = notes.get("announcements") or []
        if anns and "Course Info & Syllabus" in self.enabled_categories:
            info_dir = self.resolve_subfolder(course_dir, "Course Info & Syllabus")
            blocks = [f"# {course.display_name} — Announcements\n"]
            for ann in anns:
                meta = " · ".join(x for x in (ann.get("posted_at"), ann.get("author")) if x)
                blocks.append(f"## {ann.get('title', 'Announcement')}")
                if meta:
                    blocks.append(f"*{meta}*")
                if ann.get("body_md"):
                    blocks.append(ann["body_md"])
                blocks.append("---")
            doc = "\n\n".join(blocks).rstrip("-\n") + "\n"
            self._write_markdown_if_changed(
                info_dir / "Announcements.md", doc, f"{info_dir.name}/Announcements.md", stats
            )

        # 3. Assignment instructions
        asgns = notes.get("assignments") or []
        if asgns and "Assignments" in self.enabled_categories:
            asgn_root = self.resolve_subfolder(course_dir, "Assignments")
            for a in asgns:
                if self._is_cancelled():
                    return
                title = (a.get("title") or "").strip()
                body_md = (a.get("body_md") or "").strip()
                if not title or not body_md:
                    continue
                fake_item = MaterialItem(file_id="", filename=title, download_url="", source="assignment", context=title)
                grp = self.extract_unit_group(fake_item, "Assignments")
                target_dir = (asgn_root / grp) if (grp and (asgn_root / grp).exists()) else asgn_root
                safe_title = sanitize_filename(title)[:80]
                dest = target_dir / f"{safe_title}_Instructions.md"
                meta_lines = [f"# {title}", ""]
                if a.get("due_at"):
                    meta_lines.append(f"- **Due:** {a['due_at']}")
                if a.get("points") is not None:
                    meta_lines.append(f"- **Points:** {a['points']}")
                if len(meta_lines) > 2:
                    meta_lines.append("")
                meta_lines.append(body_md)
                rel = f"{asgn_root.name}/{grp}/{dest.name}" if target_dir != asgn_root else f"{asgn_root.name}/{dest.name}"
                self._write_markdown_if_changed(dest, "\n".join(meta_lines) + "\n", rel, stats)

        # 3b. Course Wiki Pages (Canvas Pages -> Course Info & Syllabus/Pages/*.md)
        pages = notes.get("pages") or []
        if pages and "Course Info & Syllabus" in self.enabled_categories and not self._is_cancelled():
            info_dir = self.resolve_subfolder(course_dir, "Course Info & Syllabus")
            pages_dir = info_dir / "Pages"
            for pg in pages:
                if self._is_cancelled():
                    return
                ptitle = (pg.get("title") or "").strip()
                pbody = (pg.get("body_md") or "").strip()
                if not ptitle or not pbody:
                    continue
                fname = sanitize_filename(ptitle)[:80] + ".md"
                hdr = f"# {ptitle}\n"
                if pg.get("updated_at"):
                    hdr += f"\n*Updated: {pg['updated_at']}*\n"
                self._write_markdown_if_changed(
                    pages_dir / fname, f"{hdr}\n{pbody}\n", f"{info_dir.name}/Pages/{fname}", stats
                )

        # 3c. Discussion Topics (Course Info & Syllabus/Discussions.md)
        discussions = notes.get("discussions") or []
        if discussions and "Course Info & Syllabus" in self.enabled_categories and not self._is_cancelled():
            info_dir = self.resolve_subfolder(course_dir, "Course Info & Syllabus")
            dblocks = [f"# {course.display_name} — Discussions\n"]
            for d in discussions:
                meta = " · ".join(x for x in (d.get("posted_at"), d.get("author")) if x)
                dblocks.append(f"## {d.get('title', 'Discussion')}")
                if meta:
                    dblocks.append(f"*{meta}*")
                if d.get("body_md"):
                    dblocks.append(d["body_md"])
                dblocks.append("---")
            ddoc = "\n\n".join(dblocks).rstrip("-\n") + "\n"
            self._write_markdown_if_changed(
                info_dir / "Discussions.md", ddoc, f"{info_dir.name}/Discussions.md", stats
            )

        # 3d. Deadlines Calendar (.ics)
        deadlines: List[dict] = []
        if not self._is_cancelled():
            try:
                deadlines = self.client.fetch_course_deadlines(course, cancel_event=self.cancel_event)
            except Exception:
                deadlines = []
        if deadlines and "Course Info & Syllabus" in self.enabled_categories and not self._is_cancelled():
            info_dir = self.resolve_subfolder(course_dir, "Course Info & Syllabus")
            ics_text = build_deadlines_ics(deadlines, cal_name=f"{course.short_code} Deadlines")
            self._write_markdown_if_changed(
                info_dir / "Course_Deadlines.ics", ics_text, f"{info_dir.name}/Course_Deadlines.ics", stats
            )

        # 4. Study Index (Course_Index.md — ready for Obsidian / Notion / NotebookLM)
        sections: Dict[str, List[Tuple[str, int]]] = {}
        if course_dir.exists() and not self._is_cancelled():
            for root_str, dirs, files in os.walk(course_dir):
                dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in {"__pycache__", "node_modules"})
                root_p = Path(root_str)
                for fn in sorted(files):
                    if fn in ("Course_Index.md", "NotebookLM_Study_Pack.md") or fn.startswith("."):
                        continue
                    fp = root_p / fn
                    rel = fp.relative_to(course_dir).as_posix()
                    top_cat = rel.split("/", 1)[0] if "/" in rel else "General"
                    try:
                        sz = fp.stat().st_size
                    except Exception:
                        sz = 0
                    sections.setdefault(top_cat, []).append((rel, sz))
            if sections:
                lines = [
                    f"# {course.display_name}",
                    "",
                    f"- **Semester:** {course.semester_code} ({course.semester_detail})",
                    f"- **Platform:** {self.client.platform_label}",
                    f"- **Updated:** {time.strftime('%Y-%m-%d %H:%M')}",
                    "",
                ]
                for cat in sorted(sections.keys()):
                    cat_files = sections[cat]
                    lines.append(f"## {cat} ({len(cat_files)})")
                    lines.append("")
                    for rel, sz in cat_files[:250]:
                        enc = urllib.parse.quote(rel, safe="/")
                        kb = f"{sz / 1024:.1f} KB" if sz < 1024 * 1024 else f"{sz / (1024 * 1024):.1f} MB"
                        lines.append(f"- [{rel}]({enc}) — {kb}")
                    if len(cat_files) > 250:
                        lines.append(f"- *…and {len(cat_files) - 250} more files*")
                    lines.append("")
                idx_path = course_dir / "Course_Index.md"
                self._write_markdown_if_changed(idx_path, "\n".join(lines), "Course_Index.md", stats)

        # 5. AI / NotebookLM Combined Study Pack (NotebookLM_Study_Pack.md)
        if self.export_study_pack and course_dir.exists() and not self._is_cancelled():
            pack_parts = [
                f"# {course.display_name} — AI / NotebookLM Study Pack",
                "",
                f"> Generated {time.strftime('%Y-%m-%d %H:%M')} · Platform: {self.client.platform_label} · Semester: {course.semester_code}",
                "",
            ]
            has_rich_body = False
            if syl_md:
                has_rich_body = True
                pack_parts.extend(["## Syllabus", "", syl_md, ""])
            if deadlines:
                has_rich_body = True
                pack_parts.append("## Key Deadlines & Assessments\n")
                for dl in deadlines[:40]:
                    due_s = (dl.get("due_at") or "")[:16].replace("T", " ")
                    pts_s = f" ({dl['points']} pts)" if dl.get("points") is not None else ""
                    pack_parts.append(f"- **{dl.get('title', 'Item')}**{pts_s} — Due: `{due_s}`")
                pack_parts.append("")
            if anns:
                has_rich_body = True
                pack_parts.append("## Recent Announcements\n")
                for ann in anns[:15]:
                    meta = f" ({ann.get('posted_at', '')})" if ann.get("posted_at") else ""
                    pack_parts.append(f"### {ann.get('title', 'Announcement')}{meta}\n")
                    if ann.get("body_md"):
                        pack_parts.append(ann["body_md"][:1200] + "\n")
            if asgns:
                has_rich_body = True
                pack_parts.append("## Assignment Briefs\n")
                for a in asgns[:20]:
                    due_s = f" · Due: {a['due_at']}" if a.get("due_at") else ""
                    pack_parts.append(f"### {a.get('title', 'Assignment')}{due_s}\n")
                    pack_parts.append((a.get("body_md") or "")[:1500] + "\n")
            if pages:
                has_rich_body = True
                pack_parts.append("## Course Wiki Pages\n")
                for pg in pages[:12]:
                    pack_parts.append(f"### {pg.get('title', 'Page')}\n")
                    pack_parts.append((pg.get("body_md") or "")[:1500] + "\n")
            if sections:
                pack_parts.append("## Complete Archived File Map\n")
                for cat in sorted(sections.keys()):
                    pack_parts.append(f"### {cat}")
                    for rel, _sz in sections[cat][:120]:
                        pack_parts.append(f"- `{rel}`")
                    pack_parts.append("")
            if has_rich_body or sections:
                pack_text = "\n".join(pack_parts).strip() + "\n"
                self._write_markdown_if_changed(
                    course_dir / "NotebookLM_Study_Pack.md", pack_text, "NotebookLM_Study_Pack.md", stats
                )

    def download_course(
        self,
        course: CourseInfo,
        past_papers_range: Optional[Tuple[int, int]] = None,
        library_client: Optional[BaseExamLibraryClient] = None,
        exclude_file_ids: Optional[Set[str]] = None,
        custom_targets: Optional[Dict[str, str]] = None,
        custom_filenames: Optional[Dict[str, str]] = None,
        extra_folders: Optional[List[str]] = None,
    ) -> dict:
        """Download all matching materials (and optional university library past papers) for a single course."""
        stats = {
            "course": course.display_name,
            "folder": "",
            "downloaded": 0,
            "skipped": 0,
            "failed": 0,
            "bytes_downloaded": 0,
            "failed_items": [],
            "by_category": {},
            "ide_cleaned": {"dirs": 0, "files": 0},
        }
        stats_lock = threading.Lock()
        self.log(f"\n=== Processing {course.display_name} ({course.semester_code}) ===")
        course_dir = self.resolve_course_folder(course)
        stats["folder"] = str(course_dir)
        self.log(f"  Destination folder: {course_dir}")

        # Create any user-defined extra custom folders (from Preview or Custom Layout)
        all_extra: List[str] = []
        if self.layout_preset == "custom":
            all_extra.extend(self.custom_layout.get("extra_folders") or [])
        if extra_folders:
            all_extra.extend(extra_folders)
        seen_extra: Set[str] = set()
        for raw_f in all_extra:
            nf = normalize_rel_folder(raw_f)
            if nf and nf.lower() not in seen_extra:
                seen_extra.add(nf.lower())
                fp_dir = course_dir / Path(*nf.split("/"))
                if not fp_dir.exists():
                    fp_dir.mkdir(parents=True, exist_ok=True)
                    self.created_paths.append(fp_dir)
                    self.log(f"  [Folder] Created custom folder {nf}/")

        custom_map: Dict[str, str] = {}
        for k, v in (custom_targets or {}).items():
            custom_map[str(k)] = normalize_rel_folder(str(v))

        rename_map: Dict[str, str] = {}
        for k, v in (custom_filenames or {}).items():
            cleaned_nm = sanitize_filename(str(v))
            if cleaned_nm and cleaned_nm != "unnamed":
                rename_map[str(k)] = cleaned_nm

        max_bytes = self.max_file_size_mb * 1024 * 1024 if self.max_file_size_mb > 0 else 0

        items = self.discover_materials(course) if self.enabled_categories else []
        excluded = exclude_file_ids or set()
        filtered = [
            it for it in items
            if it.category and it.category in self.enabled_categories and str(it.file_id) not in excluded
        ]

        if not filtered and self.enabled_categories:
            self.log(f"  No matching LMS downloadable files found for {course.short_code}.")

        GROUPABLE_DOC_CATEGORIES = {"Assignments", "Tutorial Notes", "Lab Notes", "Lecture Notes"}
        unit_group_counts: Dict[Tuple[str, str], int] = {}
        unit_group_has_archive: Dict[Tuple[str, str], bool] = {}
        for it in filtered:
            if it.category in GROUPABLE_DOC_CATEGORIES:
                grp = self.extract_unit_group(it, it.category)
                if grp:
                    key = (it.category, grp)
                    unit_group_counts[key] = unit_group_counts.get(key, 0) + 1
                    if is_archive_filename(it.filename):
                        unit_group_has_archive[key] = True

        self.log(f"  Found {len(filtered)} matching items to process.")
        total = len(filtered)
        touched_code_root = False
        completed_count = 0

        def _dir_from_rel(rel_folder: str) -> Path:
            return (course_dir / Path(*rel_folder.split("/"))) if rel_folder else course_dir

        # Pre-write unified IDE Java source-root settings before Java files hit disk so an
        # already-open VS Code window never guesses fragmented sub-folder source roots mid-download.
        has_java_candidates = any(
            Path(it.filename).suffix.lower() in {".java", ".jar"}
            or (it.category == "Code" and is_archive_filename(it.filename))
            for it in filtered
        )
        pre_written_ide_cfgs: List[Path] = []
        if has_java_candidates and self.layout_preset != "flat":
            code_root_pre_rel = self._category_root_name(course_dir, "Code")
            if code_root_pre_rel:
                code_root_pre = _dir_from_rel(code_root_pre_rel)
                pre_rep = write_unified_java_ide_config(code_root_pre, course_dir=course_dir)
                pre_written_ide_cfgs = [Path(p) for p in pre_rep["written"]]
                for p in pre_written_ide_cfgs:
                    if p not in self.created_paths:
                        self.created_paths.append(p)

        def process_one(item: MaterialItem) -> bool:
            nonlocal touched_code_root, completed_count
            if self._is_cancelled():
                return False

            is_arc = is_archive_filename(item.filename)
            fid_str = str(item.file_id)
            effective_name = item.filename
            if fid_str in rename_map:
                new_nm = rename_map[fid_str]
                orig_ext = Path(item.filename).suffix
                if orig_ext and not Path(new_nm).suffix:
                    new_nm += orig_ext
                effective_name = new_nm
            is_code_item = (item.category == "Code") or (
                not is_arc and Path(effective_name).suffix.lower() in CODE_EXTENSIONS
            )
            if is_code_item and not is_arc:
                effective_name = sanitize_code_filename(effective_name)
            has_custom_target = fid_str in custom_map
            planned_folder = (
                (sanitize_code_rel_folder(custom_map[fid_str], keep_numbered_root=(self.layout_preset == "numbered")) if is_code_item else custom_map[fid_str])
                if has_custom_target
                else self._compute_item_rel_folder(item, course_dir, unit_group_counts, unit_group_has_archive)
            )
            tag_label = (planned_folder.split("/")[0] if planned_folder else item.category) or "Files"

            if max_bytes > 0 and item.size > max_bytes:
                mb = item.size / (1024 * 1024)
                self.log(f"  [Skip] {effective_name} ({mb:.1f} MB) exceeds {self.max_file_size_mb} MB limit")
                with stats_lock:
                    stats["skipped"] += 1
                return True

            try:
                # 1. Any archive / decompressible file
                if is_arc:
                    planned_dir = _dir_from_rel(planned_folder)
                    if planned_folder and planned_dir.exists() and any(planned_dir.iterdir()):
                        self.log(f"  [Skip] {planned_folder}/ already exists")
                        with stats_lock:
                            stats["skipped"] += 1
                        return True

                    with tempfile.TemporaryDirectory() as tmpdir:
                        tmp_arc = Path(tmpdir) / item.filename
                        stage_dir = Path(tmpdir) / "extracted"
                        dl_bytes = self.client.download_to_file(
                            item.download_url, tmp_arc, cancel_event=self.cancel_event
                        )

                        extracted_ok = self._extract_to_staging(tmp_arc, stage_dir)
                        if extracted_ok:
                            self._clean_junk_entries(stage_dir)
                            unwrapped = self._unwrap_single_wrappers(stage_dir)
                            self._decompose_nested_archives(unwrapped)

                            final_cat = item.category
                            final_folder = planned_folder
                            if not has_custom_target and final_cat == "Code" and not self._dir_contains_code(unwrapped):
                                final_cat = self._reclassify_non_code_archive(item)
                                if final_cat not in self.enabled_categories:
                                    with stats_lock:
                                        stats["skipped"] += 1
                                    return True
                                tmp_it = MaterialItem(
                                    file_id=item.file_id,
                                    filename=item.filename,
                                    download_url=item.download_url,
                                    size=item.size,
                                    content_type=item.content_type,
                                    source=item.source,
                                    context=item.context,
                                    category=final_cat,
                                )
                                final_folder = self._compute_item_rel_folder(
                                    tmp_it, course_dir, unit_group_counts, unit_group_has_archive
                                )

                            ide_rep = clean_ide_artifacts(unwrapped, dry_run=False, write_root_gitignore=False)
                            if final_cat == "Code" or self._dir_contains_code(unwrapped):
                                self._sanitize_extracted_code_tree(unwrapped)
                            sub_dir = _dir_from_rel(final_folder)
                            rel_label = final_folder or archive_stem(item.filename)
                            out_tag = (final_folder.split("/")[0] if final_folder else final_cat) or "Files"

                            with self._fs_lock:
                                if not sub_dir.exists():
                                    sub_dir.mkdir(parents=True, exist_ok=True)
                                    self.created_paths.append(sub_dir)
                                n_files = self._copy_tree_contents(unwrapped, sub_dir)

                            self.log(
                                f"  [{out_tag}] Extracted {item.filename} -> {rel_label}/ ({n_files} files)"
                            )
                            with stats_lock:
                                if final_cat == "Code":
                                    touched_code_root = True
                                stats["ide_cleaned"]["dirs"] += len(ide_rep["deleted_dirs"])
                                stats["ide_cleaned"]["files"] += len(ide_rep["deleted_files"])
                                stats["downloaded"] += 1
                                stats["bytes_downloaded"] += dl_bytes
                                stats["by_category"][final_cat] = stats["by_category"].get(final_cat, 0) + 1
                        else:
                            target_dir = _dir_from_rel(planned_folder)
                            arc_out_name = sanitize_code_filename(item.filename) if is_code_item else item.filename
                            dest = target_dir / arc_out_name
                            if dest.exists():
                                self.log(f"  [Skip] {dest.name} already exists")
                                with stats_lock:
                                    stats["skipped"] += 1
                            else:
                                with self._fs_lock:
                                    if not target_dir.exists():
                                        target_dir.mkdir(parents=True, exist_ok=True)
                                        self.created_paths.append(target_dir)
                                    shutil.copy2(tmp_arc, dest)
                                    self.created_paths.append(dest)
                                self.log(f"  [{tag_label}] Saved archive {item.filename} (could not unpack)")
                                with stats_lock:
                                    if item.category == "Code":
                                        touched_code_root = True
                                    stats["downloaded"] += 1
                                    stats["bytes_downloaded"] += dl_bytes
                                    stats["by_category"][item.category] = stats["by_category"].get(item.category, 0) + 1

                # 2. All regular files (Code, Groupable docs, Syllabus, Exams, Custom-dragged targets)
                else:
                    target_dir = _dir_from_rel(planned_folder)
                    dest = safe_dest_path(target_dir / effective_name)
                    rel_label = f"{planned_folder}/{dest.name}" if planned_folder else dest.name
                    if dest.exists() and (item.size == 0 or dest.stat().st_size == item.size):
                        self.log(f"  [Skip] {rel_label} already exists")
                        with stats_lock:
                            if item.category == "Code":
                                touched_code_root = True
                            stats["skipped"] += 1
                    else:
                        with self._fs_lock:
                            if not target_dir.exists():
                                target_dir.mkdir(parents=True, exist_ok=True)
                                self.created_paths.append(target_dir)
                        dl_bytes = self.client.download_to_file(
                            item.download_url, dest, cancel_event=self.cancel_event
                        )
                        with stats_lock:
                            if item.category == "Code":
                                touched_code_root = True
                            self.created_paths.append(dest)
                            stats["downloaded"] += 1
                            stats["bytes_downloaded"] += dl_bytes
                            stats["by_category"][item.category] = stats["by_category"].get(item.category, 0) + 1
                        self.log(f"  [{tag_label}] Saved {rel_label}")

            except DownloadCancelledError:
                return False
            except Exception as exc:
                with stats_lock:
                    stats["failed"] += 1
                    stats["failed_items"].append({"filename": item.filename, "error": str(exc)})
                self.log(f"  [Error] Failed {item.filename}: {exc}")
            finally:
                with stats_lock:
                    completed_count += 1
                    cur_done = completed_count
                if self.progress_cb and not self._is_cancelled():
                    self.progress_cb(cur_done, total, f"{course.short_code}: {cur_done}/{total} ({item.filename})")
            return True

        if total > 0:
            if self.concurrency > 1 and total > 1:
                with ThreadPoolExecutor(max_workers=self.concurrency) as pool:
                    futs = [pool.submit(process_one, it) for it in filtered]
                    for fut in as_completed(futs):
                        try:
                            fut.result()
                        except DownloadCancelledError:
                            break
                        if self._is_cancelled():
                            for pending in futs:
                                pending.cancel()
                            break
            else:
                for it in filtered:
                    if self._is_cancelled():
                        break
                    process_one(it)

            if self._is_cancelled():
                self.log("  Download cancelled by user.")

        # Consolidate Code/ workspace: remove nested IDE junk, write Code/.gitignore, and unify Java source root
        if not self._is_cancelled():
            code_root_rel = self._category_root_name(course_dir, "Code")
            code_root = _dir_from_rel(code_root_rel) if code_root_rel else self._find_existing_subfolder(course_dir, "Code")
            if code_root is not None and code_root.exists():
                if touched_code_root:
                    rep = clean_ide_artifacts(code_root, dry_run=False, write_root_gitignore=True)
                    stats["ide_cleaned"]["dirs"] += len(rep["deleted_dirs"])
                    stats["ide_cleaned"]["files"] += len(rep["deleted_files"])
                    gi = code_root / ".gitignore"
                    if gi.exists() and gi not in self.created_paths:
                        self.created_paths.append(gi)
                    if stats["ide_cleaned"]["dirs"] or stats["ide_cleaned"]["files"]:
                        self.log(
                            f"  [IDE Cleanup] Removed {stats['ide_cleaned']['dirs']} redundant IDE folders & "
                            f"{stats['ide_cleaned']['files']} redundant IDE files; consolidated Code/.gitignore"
                        )
                # Clean up pre-written Java-only keys if downloaded archives turned out to contain 0 .java files
                if pre_written_ide_cfgs and "java" not in detect_code_languages(code_root):
                    java_keys = {"java.project.sourcePaths", "java.project.outputPath", "java.project.referencedLibraries"}
                    for p_cfg in pre_written_ide_cfgs:
                        try:
                            if p_cfg.is_file():
                                data = json.loads(p_cfg.read_text(encoding="utf-8"))
                                if isinstance(data, dict):
                                    for jk in java_keys:
                                        data.pop(jk, None)
                                    if data:
                                        p_cfg.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                                    else:
                                        p_cfg.unlink(missing_ok=True)
                                        if p_cfg.parent.is_dir() and not any(p_cfg.parent.iterdir()):
                                            p_cfg.parent.rmdir()
                        except Exception:
                            pass

                ws_rep = configure_code_workspace(
                    code_root, sanitize_names=True, course_dir=course_dir, write_ide_config=True
                )
                for p_str in ws_rep.get("ide_configs_written", []):
                    p_obj = Path(p_str)
                    if p_obj not in self.created_paths:
                        self.created_paths.append(p_obj)
                j_rep = ws_rep.get("java") or {}
                k_rep = ws_rep.get("kotlin") or {}
                details = []
                if j_rep.get("updated"):
                    details.append(f"synced {j_rep['updated']} Java package header(s)")
                if j_rep.get("imports_updated"):
                    details.append(f"updated {j_rep['imports_updated']} Java import(s)")
                if j_rep.get("public_type_renames"):
                    details.append(f"aligned {j_rep['public_type_renames']} Java public class filename(s)")
                if k_rep.get("updated"):
                    details.append(f"synced {k_rep['updated']} Kotlin package header(s)")
                if ws_rep.get("cpp_includes_updated"):
                    details.append(f"updated {ws_rep['cpp_includes_updated']} C/C++ #include(s)")
                if ws_rep.get("ide_configs_written"):
                    lang_lbl = "/".join(ws_rep.get("languages") or [])
                    details.append(f"configured VS Code workspace ({lang_lbl or code_root.name})")
                if details:
                    self.log("  [Code Workspace] " + ", ".join(details))

        # Optional: Download Past Exam Papers from the selected university's exam library
        if past_papers_range and not self._is_cancelled():
            y_from, y_to = past_papers_range
            lib_cli = library_client
            if lib_cli is None:
                inferred_school = infer_university_from_url(getattr(self.client, "base_url", ""))
                lib_cli = create_exam_library_client(
                    school_id=inferred_school,
                    username=self.client.username,
                    password=self.client.password,
                    seed_cookie_jar=getattr(self.client, "cookie_jar", None),
                )
            if lib_cli is None:
                self.log("  [Past Papers] No exam repository configured for this university — skipped.")
            else:
                try:
                    pp_stats = lib_cli.download_course_past_papers(
                        course=course,
                        course_dir=course_dir,
                        year_from=y_from,
                        year_to=y_to,
                        log=self.log,
                        progress_cb=self.progress_cb,
                        cancel_event=self.cancel_event,
                        created_paths=self.created_paths,
                    )
                    stats["downloaded"] += pp_stats["downloaded"]
                    stats["skipped"] += pp_stats["skipped"]
                    stats["failed"] += pp_stats["failed"]
                    if pp_stats["downloaded"]:
                        stats["by_category"]["Past Papers"] = pp_stats["downloaded"]
                except DownloadCancelledError:
                    self.log("  Past paper download cancelled by user.")
                except Exception as exc:
                    stats["failed"] += 1
                    self.log(f"  [Error] {lib_cli.source_name} past papers failed: {exc}")

        # Optional: Export Syllabus, Announcements, Assignment Instructions & Study Index (.md)
        if self.export_markdown and self.enabled_categories and not self._is_cancelled():
            self._export_course_markdown(course, course_dir, stats)

        self.log(
            f"=== Finished {course.short_code}: "
            f"{stats['downloaded']} downloaded, {stats['skipped']} skipped, {stats['failed']} failed ==="
        )
        return stats


class _COM_GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _pick_folder_com_sta(initial_dir: str = "") -> Optional[str]:
    """
    Open the native modern Windows Vista/10/11 IFileOpenDialog (FOS_PICKFOLDERS)
    directly via COM ctypes with the current foreground window as owner.
    Zero PowerShell, zero .NET, opens instantly and strictly on top of the app window.
    """
    ole32 = ctypes.windll.ole32
    shell32 = ctypes.windll.shell32
    user32 = ctypes.windll.user32

    CLSID_FileOpenDialog = _COM_GUID(
        0xDC1C5A9C, 0xE88A, 0x4DDE, (ctypes.c_ubyte * 8)(0xA5, 0xA1, 0x60, 0xF8, 0x2A, 0x20, 0xAE, 0xF7)
    )
    IID_IFileOpenDialog = _COM_GUID(
        0xD57C7288, 0xD4AD, 0x4768, (ctypes.c_ubyte * 8)(0xBE, 0x02, 0x9D, 0x96, 0x95, 0x32, 0xD9, 0x60)
    )
    IID_IShellItem = _COM_GUID(
        0x43826D1E, 0xE718, 0x42EE, (ctypes.c_ubyte * 8)(0xBC, 0x55, 0xA1, 0xE2, 0x61, 0xC3, 0x7B, 0xFE)
    )

    COINIT_APARTMENTTHREADED = 0x2
    CLSCTX_INPROC_SERVER = 0x1
    FOS_PICKFOLDERS = 0x00000020
    FOS_FORCEFILESYSTEM = 0x00000040
    FOS_PATHMUSTEXIST = 0x00000800
    SIGDN_FILESYSPATH = 0x80058000
    HRESULT_CANCELLED = 0x800704C7

    hr_init = ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
    did_init = hr_init in (0, 1)  # S_OK or S_FALSE

    dialog_ptr = ctypes.c_void_p()
    init_item_ptr = ctypes.c_void_p()
    result_item_ptr = ctypes.c_void_p()
    psz_path = ctypes.c_void_p()

    try:
        hr = ole32.CoCreateInstance(
            ctypes.byref(CLSID_FileOpenDialog),
            None,
            CLSCTX_INPROC_SERVER,
            ctypes.byref(IID_IFileOpenDialog),
            ctypes.byref(dialog_ptr),
        )
        if hr != 0 or not dialog_ptr.value:
            return None

        vtbl = ctypes.cast(dialog_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        GetOptions = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD))(vtbl[10])
        SetOptions = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.DWORD)(vtbl[9])
        SetFolder = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(vtbl[12])
        SetTitle = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.LPCWSTR)(vtbl[17])
        Show = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.HWND)(vtbl[3])
        GetResult = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(vtbl[20])

        opts = wintypes.DWORD(0)
        GetOptions(dialog_ptr, ctypes.byref(opts))
        SetOptions(dialog_ptr, opts.value | FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST)
        SetTitle(dialog_ptr, "Select Folder to Save Course Materials")

        if initial_dir and Path(initial_dir).exists():
            shell32.SHCreateItemFromParsingName.argtypes = [
                wintypes.LPCWSTR,
                ctypes.c_void_p,
                ctypes.POINTER(_COM_GUID),
                ctypes.POINTER(ctypes.c_void_p),
            ]
            shell32.SHCreateItemFromParsingName.restype = ctypes.c_long
            hr_item = shell32.SHCreateItemFromParsingName(
                str(Path(initial_dir)),
                None,
                ctypes.byref(IID_IShellItem),
                ctypes.byref(init_item_ptr),
            )
            if hr_item == 0 and init_item_ptr.value:
                SetFolder(dialog_ptr, init_item_ptr)

        hwnd_owner = user32.GetForegroundWindow()
        hr_show = Show(dialog_ptr, hwnd_owner)
        if (hr_show & 0xFFFFFFFF) == HRESULT_CANCELLED or hr_show != 0:
            return None

        if GetResult(dialog_ptr, ctypes.byref(result_item_ptr)) != 0 or not result_item_ptr.value:
            return None

        item_vtbl = ctypes.cast(result_item_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        GetDisplayName = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)
        )(item_vtbl[5])

        if GetDisplayName(result_item_ptr, SIGDN_FILESYSPATH, ctypes.byref(psz_path)) == 0 and psz_path.value:
            return ctypes.wstring_at(psz_path.value)
        return None
    finally:
        if psz_path.value:
            ole32.CoTaskMemFree(psz_path)
        for ptr in (result_item_ptr, init_item_ptr, dialog_ptr):
            if ptr.value:
                try:
                    vt = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                    Release = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vt[2])
                    Release(ptr)
                except Exception:
                    pass
        if did_init:
            ole32.CoUninitialize()


def pick_folder_windows(initial_dir: str = "") -> Optional[str]:
    """Run the native COM folder dialog on a clean dedicated STA thread."""
    result: Dict[str, Optional[str]] = {"path": None, "error": None}

    def _run():
        try:
            result["path"] = _pick_folder_com_sta(initial_dir)
        except Exception as exc:
            result["error"] = str(exc)

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    t.join()
    if result["error"]:
        raise RuntimeError(f"Could not open folder picker: {result['error']}")
    return result["path"]


def find_existing_course_folder_name(base_dir: Path, course: CourseInfo) -> Optional[str]:
    if not base_dir.exists():
        return None
    short_upper = course.short_code.upper()
    pattern = re.compile(rf"^{re.escape(short_upper)}(?:$|[\s_\-\.])", re.IGNORECASE)
    matches = [e.name for e in base_dir.iterdir() if e.is_dir() and pattern.match(e.name)]
    if not matches:
        return None
    matches.sort(key=lambda n: (-len(n), n.lower()))
    return matches[0]


def load_sync_history() -> Dict[str, dict]:
    if SYNC_HISTORY_PATH.exists():
        try:
            data = json.loads(SYNC_HISTORY_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {}


def save_sync_history(history: Dict[str, dict]) -> None:
    try:
        SYNC_HISTORY_PATH.write_text(
            json.dumps(history, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    except Exception:
        pass


def record_course_sync(course: CourseInfo, stats: dict) -> None:
    hist = load_sync_history()
    key = f"{course.platform}:{course.course_id}"
    hist[key] = {
        "last_synced": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "short_code": course.short_code,
        "downloaded": int(stats.get("downloaded", 0)),
        "skipped": int(stats.get("skipped", 0)),
        "failed": int(stats.get("failed", 0)),
        "folder": stats.get("folder", ""),
    }
    save_sync_history(hist)


def scan_folder_stats(folder: Path) -> Tuple[int, int]:
    """Return (file_count, total_bytes) for a course folder, skipping hidden/cache dirs."""
    count = 0
    total_sz = 0
    if not folder.exists() or not folder.is_dir():
        return 0, 0
    try:
        for root_str, dirs, files in os.walk(folder):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d not in {"__pycache__", "node_modules"}]
            for fn in files:
                if fn.startswith("."):
                    continue
                count += 1
                try:
                    total_sz += os.path.getsize(os.path.join(root_str, fn))
                except OSError:
                    pass
    except Exception:
        pass
    return count, total_sz


def scan_local_library(
    base_dir: Path,
    query: str = "",
    ext_group: str = "all",
    course_filter: str = "",
    limit: int = 300,
) -> dict:
    """Scan local Save Folder for the Local Library (本地书阁) instant search & archive overview."""
    result = {
        "root": str(base_dir),
        "total_courses": 0,
        "total_files": 0,
        "total_bytes": 0,
        "courses": [],
        "files": [],
        "truncated": False,
    }
    if not base_dir.exists() or not base_dir.is_dir():
        return result

    q = (query or "").strip().lower()
    cf = (course_filter or "").strip().lower()
    eg = (ext_group or "all").strip().lower()

    pdf_exts = {".pdf"}
    slide_exts = {".ppt", ".pptx", ".pps", ".ppsx", ".key", ".odp"}
    doc_exts = {".doc", ".docx", ".txt", ".md", ".rtf", ".xls", ".xlsx", ".csv"}

    matched_files = []
    try:
        top_dirs = sorted(
            [e for e in base_dir.iterdir() if e.is_dir() and not e.name.startswith(".")],
            key=lambda p: p.name.lower(),
        )
    except Exception:
        top_dirs = []

    for cdir in top_dirs:
        c_count = 0
        c_bytes = 0
        cat_counts: Dict[str, int] = {}
        cname = cdir.name
        cname_low = cname.lower()

        for root_str, dirs, files in os.walk(cdir):
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in {"__pycache__", "node_modules", "out", "build"})
            root_p = Path(root_str)
            for fn in files:
                if fn.startswith("."):
                    continue
                fp = root_p / fn
                try:
                    st = fp.stat()
                    sz = st.st_size
                    mtime = st.st_mtime
                except OSError:
                    sz = 0
                    mtime = 0.0
                c_count += 1
                c_bytes += sz
                rel = fp.relative_to(cdir).as_posix()
                cat = rel.split("/", 1)[0] if "/" in rel else "General"
                cat_counts[cat] = cat_counts.get(cat, 0) + 1

                if cf and cname_low != cf:
                    continue

                ext = fp.suffix.lower()
                if eg == "pdf" and ext not in pdf_exts:
                    continue
                elif eg == "slides" and ext not in slide_exts:
                    continue
                elif eg == "code" and ext not in CODE_EXTENSIONS:
                    continue
                elif eg == "past_papers" and "past paper" not in cat.lower() and "exam" not in cat.lower():
                    continue
                elif eg == "notes" and ext not in doc_exts:
                    continue

                if q:
                    hay = f"{cname_low} {rel.lower()}"
                    if not all(tok in hay for tok in q.split()):
                        continue

                matched_files.append(
                    {
                        "name": fn,
                        "rel_path": rel,
                        "full_path": str(fp),
                        "course": cname,
                        "category": cat,
                        "ext": ext.lstrip(".").upper() or "FILE",
                        "size": sz,
                        "mtime": int(mtime),
                    }
                )

        if c_count > 0:
            result["courses"].append(
                {
                    "name": cname,
                    "path": str(cdir),
                    "file_count": c_count,
                    "total_bytes": c_bytes,
                    "categories": cat_counts,
                }
            )
            result["total_courses"] += 1
            result["total_files"] += c_count
            result["total_bytes"] += c_bytes

    matched_files.sort(key=lambda x: (-x["mtime"], x["course"].lower(), x["name"].lower()))
    if len(matched_files) > limit:
        result["truncated"] = True
        matched_files = matched_files[:limit]
    result["files"] = matched_files
    return result


def scan_local_duplicates(base_dir: Path, max_groups: int = 80) -> dict:
    """Detect byte-identical duplicate files using fast size bucketing + SHA-256 verification."""
    out = {"groups": [], "total_groups": 0, "reclaimable_bytes": 0}
    if not base_dir.exists() or not base_dir.is_dir():
        return out

    by_size: Dict[int, List[Path]] = {}
    for root_str, dirs, files in os.walk(base_dir):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in {"__pycache__", "node_modules", "out", "build"}]
        root_p = Path(root_str)
        for fn in files:
            if fn.startswith("."):
                continue
            fp = root_p / fn
            try:
                sz = fp.stat().st_size
            except OSError:
                continue
            if sz <= 0:
                continue
            by_size.setdefault(sz, []).append(fp)

    groups = []
    reclaimable = 0
    for sz, paths in by_size.items():
        if len(paths) < 2:
            continue
        by_hash: Dict[str, List[Path]] = {}
        for fp in paths:
            try:
                h = hashlib.sha256()
                with open(fp, "rb") as f:
                    while True:
                        blk = f.read(65536)
                        if not blk:
                            break
                        h.update(blk)
                digest = h.hexdigest()
                by_hash.setdefault(digest, []).append(fp)
            except OSError:
                continue
        for digest, dup_paths in by_hash.items():
            if len(dup_paths) < 2:
                continue
            dup_paths.sort(key=lambda p: (len(str(p)), str(p).lower()))
            reclaimable += sz * (len(dup_paths) - 1)
            groups.append(
                {
                    "hash": digest[:12],
                    "size": sz,
                    "reclaimable": sz * (len(dup_paths) - 1),
                    "files": [
                        {
                            "name": p.name,
                            "rel_path": p.relative_to(base_dir).as_posix(),
                            "full_path": str(p),
                        }
                        for p in dup_paths
                    ],
                }
            )

    groups.sort(key=lambda g: -g["reclaimable"])
    out["total_groups"] = len(groups)
    out["reclaimable_bytes"] = reclaimable
    out["groups"] = groups[:max_groups]
    return out


def move_file_to_recycle_bin(target: Path) -> None:
    """Safely send a file to the Windows Recycle Bin (never permanent delete)."""
    class _SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE = 3
    FOF_SILENT = 0x0004
    FOF_NOCONFIRMATION = 0x0010
    FOF_ALLOWUNDO = 0x0040
    FOF_NOERRORUI = 0x0400

    op = _SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = str(target) + "\0\0"
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if rc != 0 or op.fAnyOperationsAborted:
        raise RuntimeError(f"Could not move file to Recycle Bin (code {rc}).")


def serialize_courses(courses: List[CourseInfo], download_dir: str) -> List[dict]:
    base_dir = Path(download_dir) if (download_dir and str(download_dir).strip()) else None
    hist = load_sync_history()
    out = []
    for c in courses:
        existing_name = find_existing_course_folder_name(base_dir, c) if base_dir is not None else None
        local_files = 0
        local_size = 0
        existing_path = ""
        if existing_name and base_dir is not None:
            folder_p = base_dir / existing_name
            existing_path = str(folder_p)
            local_files, local_size = scan_folder_stats(folder_p)
        h_rec = hist.get(f"{c.platform}:{c.course_id}") or {}
        out.append(
            {
                "course_id": c.course_id,
                "course_code": c.course_code,
                "short_code": c.short_code,
                "name": c.name,
                "display_name": c.display_name,
                "term_name": c.term_name,
                "semester_code": c.semester_code,
                "semester_detail": c.semester_detail,
                "existing_folder": existing_name,
                "existing_folder_path": existing_path,
                "local_files": local_files,
                "local_size": local_size,
                "last_synced": h_rec.get("last_synced", ""),
            }
        )
    return out


def _make_log_entry(line: str) -> Optional[dict]:
    """Parse a raw downloader log line into a structured event for the UI logger."""
    clean = (line or "").strip()
    if not clean:
        return None
    ts = time.strftime("%H:%M:%S")
    kind = "info"
    tag = "Info"
    message = clean

    m_proc = re.match(r"^===\s*Processing\s+(.+?)\s*===$", clean)
    m_fin_course = re.match(r"^===\s*Finished\s+(.+?)\s*===$", clean)
    m_bracket = re.match(r"^\[([^\]]+)\]\s*(.*)$", clean)

    if m_proc:
        kind = "course"
        tag = "Course"
        message = m_proc.group(1)
    elif m_fin_course:
        kind = "done"
        tag = "Done"
        message = m_fin_course.group(1)
    elif clean.startswith("Finished:"):
        kind = "done"
        tag = "Summary"
        message = clean[len("Finished:"):].strip()
    elif m_bracket:
        btag = m_bracket.group(1).strip()
        rest = m_bracket.group(2).strip()
        btag_low = btag.lower()
        if btag_low == "error":
            kind = "error"
            tag = "Error"
            message = rest or clean
        elif btag_low == "skip":
            kind = "skip"
            tag = "Skipped"
            message = rest or clean
        elif btag_low == "ide cleanup":
            kind = "ide"
            tag = "IDE Clean"
            message = rest or clean
        elif btag_low == "java packages":
            kind = "ide"
            tag = "Java Pkg"
            message = rest or clean
        elif btag_low == "code workspace":
            kind = "ide"
            tag = "Workspace"
            message = rest or clean
        elif btag_low == "markdown":
            kind = "saved"
            tag = "Markdown"
            message = rest[6:].strip() if rest.lower().startswith("saved ") else (rest or clean)
        elif btag_low == "folder":
            kind = "info"
            tag = "Folder"
            message = rest or clean
        elif btag_low == "past papers":
            if rest.lower().startswith("saved "):
                kind = "past_paper"
                tag = "Past Paper"
                message = rest[6:].strip()
            else:
                kind = "info"
                tag = "Past Papers"
                message = rest or clean
        else:
            if rest.lower().startswith("extracted "):
                kind = "extracted"
                tag = btag
                message = rest
            elif rest.lower().startswith("saved "):
                kind = "saved"
                tag = btag
                message = rest[6:].strip()
            else:
                kind = "saved"
                tag = btag
                message = rest or clean
    elif "cancel" in clean.lower():
        kind = "cancel"
        tag = "Cancelled"
    elif clean.startswith("Scanning ") or clean.startswith("Searching "):
        kind = "scan"
        tag = "Scan"
    elif clean.startswith("Destination folder:"):
        kind = "info"
        tag = "Folder"
        message = clean[len("Destination folder:"):].strip()
    elif clean.startswith("Starting download"):
        kind = "info"
        tag = "Start"
    elif clean.startswith("Found "):
        kind = "info"
        tag = "Discovered"

    return {
        "ts": ts,
        "kind": kind,
        "tag": tag,
        "message": message,
        "raw": clean,
    }


class DesktopWebApp:
    """Local HTTP server + native Edge/Chrome standalone app window (zero external dependencies)."""

    def __init__(self, port: int = 0, open_window: bool = True):
        self.port = port
        self.open_window = open_window
        self.config = load_config()
        self.client: Optional[BaseLMSClient] = None
        self.courses: List[CourseInfo] = []
        self._preview_cache: Dict[str, Tuple[float, List[MaterialItem]]] = {}
        self.lock = threading.Lock()
        self.browse_lock = threading.Lock()
        self.browser_login_lock = threading.Lock()
        self.cancel_event = threading.Event()
        self.last_ping = time.time()
        self.shutdown_requested_at: Optional[float] = None
        self.server: Optional[ThreadingHTTPServer] = None
        self.browser_proc: Optional[subprocess.Popen] = None

        self.status = {
            "running": False,
            "percent": 0.0,
            "label": "Ready",
            "logs": [],
            "log_entries": [],
            "course_states": {},
            "summary": "",
            "error": "",
            "cancelled": False,
            "started_at": 0.0,
            "elapsed_seconds": 0.0,
            "downloaded": 0,
            "skipped": 0,
            "failed": 0,
            "bytes_downloaded": 0,
            "failed_course_ids": [],
        }

    def _append_log(self, line: str):
        entry = _make_log_entry(line)
        with self.lock:
            self.status["logs"].append(line)
            if entry is not None:
                self.status["log_entries"].append(entry)
            clean = line.strip()
            if clean.startswith("Scanning ") or clean.startswith("Searching "):
                self.status["label"] = clean

    def _start_download_job(
        self,
        course_ids: List[str],
        categories: List[str],
        download_dir: str,
        past_paper_options: Optional[Dict[str, dict]] = None,
        exclude_file_ids: Optional[Dict[str, List[str]]] = None,
        custom_targets: Optional[Dict[str, Dict[str, str]]] = None,
        custom_filenames: Optional[Dict[str, Dict[str, str]]] = None,
        extra_folders: Optional[Dict[str, List[str]]] = None,
        layout_preset: Optional[str] = None,
        custom_layout: Optional[dict] = None,
        export_markdown: Optional[bool] = None,
        export_study_pack: Optional[bool] = None,
        concurrency: Optional[int] = None,
        max_file_size_mb: Optional[int] = None,
    ):
        with self.lock:
            if self.status["running"]:
                raise RuntimeError("A download is already in progress.")
            if not self.client:
                raise RuntimeError("Please sign in first.")
            id_set = {str(x) for x in course_ids}
            selected = [c for c in self.courses if str(c.course_id) in id_set]
            if not selected:
                raise RuntimeError("No valid courses selected.")

            resolved_dir = ensure_accessible_download_dir(
                download_dir or self.config.get("download_dir", "")
            )
            if not resolved_dir:
                raise RuntimeError("FOLDER_REQUIRED")

            enabled_cats = set(categories) if categories is not None else set(CATEGORIES)
            self.config["download_dir"] = resolved_dir
            if export_markdown is not None:
                self.config["export_markdown"] = bool(export_markdown)
            if export_study_pack is not None:
                self.config["export_study_pack"] = bool(export_study_pack)
            if concurrency is not None:
                self.config["concurrency"] = max(1, min(4, int(concurrency)))
            if max_file_size_mb is not None:
                self.config["max_file_size_mb"] = max(0, int(max_file_size_mb))
            if layout_preset in LAYOUT_PRESETS:
                self.config["layout_preset"] = layout_preset
            if isinstance(custom_layout, dict):
                self.config["custom_layout"] = sanitize_custom_layout(custom_layout)
            save_config(self.config)

            pp_map: Dict[str, Tuple[int, int]] = {}
            for cid_key, opt in (past_paper_options or {}).items():
                if not isinstance(opt, dict) or not opt.get("enabled"):
                    continue
                try:
                    y_from = int(opt.get("year_from"))
                    y_to = int(opt.get("year_to"))
                    pp_map[str(cid_key)] = (min(y_from, y_to), max(y_from, y_to))
                except Exception:
                    continue

            excl_map: Dict[str, Set[str]] = {}
            for cid_key, fids in (exclude_file_ids or {}).items():
                if isinstance(fids, list):
                    excl_map[str(cid_key)] = {str(x) for x in fids}

            ct_map: Dict[str, Dict[str, str]] = {}
            for cid_key, fmap in (custom_targets or {}).items():
                if isinstance(fmap, dict):
                    ct_map[str(cid_key)] = {str(k): str(v) for k, v in fmap.items()}

            fn_map: Dict[str, Dict[str, str]] = {}
            for cid_key, fmap in (custom_filenames or {}).items():
                if isinstance(fmap, dict):
                    fn_map[str(cid_key)] = {str(k): str(v) for k, v in fmap.items()}

            ef_map: Dict[str, List[str]] = {}
            for cid_key, flist in (extra_folders or {}).items():
                if isinstance(flist, list):
                    ef_map[str(cid_key)] = [str(x) for x in flist]

            use_md = bool(self.config.get("export_markdown", True))
            use_pack = bool(self.config.get("export_study_pack", True))
            use_conc = max(1, min(4, int(self.config.get("concurrency", 3))))
            use_max_mb = max(0, int(self.config.get("max_file_size_mb", 0)))
            use_preset = self.config.get("layout_preset", "smart")
            if use_preset not in LAYOUT_PRESETS:
                use_preset = "smart"
            use_custom_layout = sanitize_custom_layout(self.config.get("custom_layout"))
            active_school_id = (
                self.config.get("school_id")
                or infer_university_from_url(getattr(self.client, "base_url", ""))
            )
            active_custom_exam_url = (self.config.get("custom_exam_url") or "").strip()
            started_ts = time.time()

            self.cancel_event.clear()
            init_line = f"Starting download for {len(selected)} selected course(s)…"
            init_entry = _make_log_entry(init_line)
            self.status = {
                "running": True,
                "percent": 2.0,
                "label": f"Preparing {len(selected)} course(s)…",
                "logs": [init_line],
                "log_entries": [init_entry] if init_entry else [],
                "course_states": {
                    c.course_id: {"state": "exists", "text": "Queued"} for c in selected
                },
                "summary": "",
                "error": "",
                "cancelled": False,
                "started_at": started_ts,
                "elapsed_seconds": 0.0,
                "downloaded": 0,
                "skipped": 0,
                "failed": 0,
                "bytes_downloaded": 0,
                "failed_course_ids": [],
            }

        base_dir = Path(self.config["download_dir"])

        def worker():
            total_courses = len(selected)
            total_dl = 0
            total_skip = 0
            total_fail = 0
            total_bytes = 0
            failed_cids: List[str] = []
            shared_lib_client = (
                create_exam_library_client(
                    school_id=active_school_id,
                    username=self.client.username,
                    password=self.client.password,
                    custom_exam_url=active_custom_exam_url,
                    seed_cookie_jar=getattr(self.client, "cookie_jar", None),
                )
                if pp_map
                else None
            )
            try:
                for c_idx, course in enumerate(selected, 1):
                    if self.cancel_event.is_set():
                        break
                    with self.lock:
                        self.status["course_states"][course.course_id] = {
                            "state": "running",
                            "text": "Scanning…",
                        }
                        self.status["label"] = f"[{c_idx}/{total_courses}] Scanning {course.short_code}…"
                        self.status["elapsed_seconds"] = round(time.time() - started_ts, 1)

                    def on_progress(done: int, total: int, label: str, ci=c_idx, cid=course.course_id):
                        frac = (done / total) if total > 0 else 1.0
                        pct = ((ci - 1 + frac) / total_courses) * 100.0
                        with self.lock:
                            self.status["percent"] = round(pct, 1)
                            self.status["label"] = f"[{ci}/{total_courses}] {label}"
                            self.status["elapsed_seconds"] = round(time.time() - started_ts, 1)
                            self.status["course_states"][cid] = {
                                "state": "running",
                                "text": f"{done}/{total}",
                            }

                    downloader = CourseDownloader(
                        client=self.client,
                        base_download_dir=base_dir,
                        enabled_categories=enabled_cats,
                        log=self._append_log,
                        progress_cb=on_progress,
                        cancel_event=self.cancel_event,
                        export_markdown=use_md,
                        export_study_pack=use_pack,
                        concurrency=use_conc,
                        max_file_size_mb=use_max_mb,
                        layout_preset=use_preset,
                        custom_layout=use_custom_layout,
                    )
                    stats = downloader.download_course(
                        course,
                        past_papers_range=pp_map.get(course.course_id),
                        library_client=shared_lib_client,
                        exclude_file_ids=excl_map.get(str(course.course_id)),
                        custom_targets=ct_map.get(str(course.course_id)),
                        custom_filenames=fn_map.get(str(course.course_id)),
                        extra_folders=ef_map.get(str(course.course_id)),
                    )
                    total_dl += stats["downloaded"]
                    total_skip += stats["skipped"]
                    total_fail += stats["failed"]
                    total_bytes += int(stats.get("bytes_downloaded", 0))
                    if not self.cancel_event.is_set():
                        record_course_sync(course, stats)

                    with self.lock:
                        self.status["downloaded"] = total_dl
                        self.status["skipped"] = total_skip
                        self.status["failed"] = total_fail
                        self.status["bytes_downloaded"] = total_bytes
                        self.status["elapsed_seconds"] = round(time.time() - started_ts, 1)
                        if stats["failed"] > 0:
                            failed_cids.append(course.course_id)
                            self.status["failed_course_ids"] = list(failed_cids)
                            self.status["course_states"][course.course_id] = {
                                "state": "error",
                                "text": f"{stats['downloaded']} ok · {stats['failed']} err",
                            }
                        else:
                            parts = []
                            if stats["downloaded"]:
                                parts.append(f"{stats['downloaded']} new")
                            if stats["skipped"]:
                                parts.append(f"{stats['skipped']} kept")
                            self.status["course_states"][course.course_id] = {
                                "state": "done",
                                "text": " · ".join(parts) if parts else "Up to date",
                            }

                summary = (
                    f"Finished: {total_dl} downloaded, {total_skip} already existed"
                    + (f", {total_fail} failed" if total_fail else ".")
                )
                self._append_log("\n" + summary)
                with self.lock:
                    self.status["percent"] = 100.0 if not self.cancel_event.is_set() else self.status["percent"]
                    self.status["label"] = "Cancelled" if self.cancel_event.is_set() else summary
                    self.status["summary"] = summary
                    self.status["cancelled"] = self.cancel_event.is_set()
                    self.status["elapsed_seconds"] = round(time.time() - started_ts, 1)
                    self.status["running"] = False
            except Exception as exc:
                self._append_log(f"[Error] {exc}")
                with self.lock:
                    self.status["error"] = str(exc)
                    self.status["label"] = f"Error: {exc}"
                    self.status["elapsed_seconds"] = round(time.time() - started_ts, 1)
                    self.status["running"] = False

        threading.Thread(target=worker, daemon=True).start()

    def _make_handler(self):
        app = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return  # Keep stdout clean

            def _send_json(self, payload: dict, code: int = 200):
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _read_json(self) -> dict:
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0:
                    return {}
                raw = self.rfile.read(length)
                try:
                    return json.loads(raw.decode("utf-8"))
                except Exception:
                    return {}

            def do_GET(self):
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path in ("/", "/index.html"):
                    app.last_ping = time.time()
                    app.shutdown_requested_at = None
                    html_bytes = UI_HTML_PATH.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(len(html_bytes)))
                    self.end_headers()
                    self.wfile.write(html_bytes)
                    return

                if parsed.path == "/api/config":
                    cfg_out = dict(app.config)
                    eff_school = cfg_out.get("school_id") or infer_university_from_url(cfg_out.get("canvas_url", ""))
                    if cfg_out.get("canvas_url") and not cfg_out.get("school_id"):
                        cfg_out["school_id"] = eff_school
                    cfg_out["past_papers_meta"] = get_past_papers_meta(
                        cfg_out.get("school_id") or "custom",
                        cfg_out.get("custom_exam_url", ""),
                    )
                    self._send_json(cfg_out)
                    return

                if parsed.path == "/api/universities":
                    self._send_json({"universities": list_universities_payload()})
                    return

                if parsed.path == "/api/status":
                    app.last_ping = time.time()
                    with app.lock:
                        payload = dict(app.status)
                        payload["logs"] = list(app.status["logs"])
                        payload["log_entries"] = list(app.status.get("log_entries", []))
                        payload["course_states"] = dict(app.status["course_states"])
                        if app.status.get("running") and app.status.get("started_at"):
                            payload["elapsed_seconds"] = round(time.time() - app.status["started_at"], 1)
                        if not app.status["running"]:
                            payload["courses"] = serialize_courses(
                                app.courses, app.config.get("download_dir", "")
                            )
                    self._send_json(payload)
                    return

                if parsed.path == "/api/local-library":
                    app.last_ping = time.time()
                    qs = urllib.parse.parse_qs(parsed.query)
                    q = (qs.get("q") or [""])[0]
                    ext = (qs.get("ext") or ["all"])[0]
                    course_f = (qs.get("course") or [""])[0]
                    dl_raw = (app.config.get("download_dir") or "").strip()
                    if not dl_raw:
                        self._send_json({
                            "root": "",
                            "folder_unset": True,
                            "total_courses": 0,
                            "total_files": 0,
                            "total_bytes": 0,
                            "courses": [],
                            "files": [],
                            "truncated": False,
                        })
                        return
                    self._send_json(scan_local_library(Path(dl_raw), query=q, ext_group=ext, course_filter=course_f))
                    return

                if parsed.path == "/api/local-duplicates":
                    app.last_ping = time.time()
                    dl_raw = (app.config.get("download_dir") or "").strip()
                    if not dl_raw:
                        self._send_json({"groups": [], "total_groups": 0, "reclaimable_bytes": 0, "folder_unset": True})
                        return
                    self._send_json(scan_local_duplicates(Path(dl_raw)))
                    return

                self.send_error(404)

            def do_POST(self):
                parsed = urllib.parse.urlparse(self.path)
                data = self._read_json()

                if parsed.path == "/api/ping":
                    app.last_ping = time.time()
                    app.shutdown_requested_at = None
                    self._send_json({"ok": True})
                    return

                if parsed.path == "/api/shutdown":
                    app.shutdown_requested_at = time.time()
                    self._send_json({"ok": True})
                    return

                def _upsert_profile(school_id: str, platform: str, url: str, custom_exam_url: str = ""):
                    profs = [p for p in (app.config.get("saved_profiles") or []) if isinstance(p, dict)]
                    uni = get_university(school_id)
                    key = f"{uni['id']}|{platform}|{url.rstrip('/').lower()}"
                    profs = [p for p in profs if f"{p.get('school_id','')}|{p.get('platform','')}|{(p.get('canvas_url') or '').rstrip('/').lower()}" != key]
                    profs.insert(0, {
                        "school_id": uni["id"],
                        "school_short": uni["short_name"],
                        "school_name": uni["name"],
                        "platform": platform,
                        "canvas_url": url,
                        "custom_exam_url": custom_exam_url,
                    })
                    app.config["saved_profiles"] = profs[:6]

                if parsed.path == "/api/login":
                    try:
                        platform = (data.get("platform") or app.config.get("platform") or "auto").strip().lower()
                        url = (data.get("canvas_url") or app.config.get("canvas_url") or "").strip()
                        if not url:
                            raise ValueError("Please choose your university & platform (or enter your LMS URL).")
                        school_id = (data.get("school_id") or "").strip().lower() or infer_university_from_url(url)
                        custom_exam_url = (data.get("custom_exam_url") or "").strip()
                        username = (data.get("username") or "").strip()
                        password = data.get("password") or ""
                        intake = int(data.get("intake_year") or infer_intake_year(username))
                        dl_dir = ensure_accessible_download_dir(
                            data.get("download_dir") if "download_dir" in data else (app.config.get("download_dir") or "")
                        )
                        remember = bool(data.get("remember", True))

                        client = create_lms_client(platform, url)
                        uinfo = client.login(username, password)
                        courses = client.get_courses(intake_year=intake)

                        app.config.update(
                            {
                                "school_id": school_id,
                                "custom_exam_url": custom_exam_url,
                                "platform": platform,
                                "canvas_url": url,
                                "username": username if remember else "",
                                "password": password if remember else "",
                                "intake_year": intake,
                                "download_dir": dl_dir,
                                "auto_login": remember,
                            }
                        )
                        _upsert_profile(school_id, client.platform, url, custom_exam_url)
                        save_config(app.config)

                        with app.lock:
                            app.client = client
                            app.courses = courses
                            app._preview_cache.clear()

                        pp_meta = get_past_papers_meta(school_id, custom_exam_url)
                        self._send_json(
                            {
                                "ok": True,
                                "school_id": pp_meta["school_id"],
                                "school_name": pp_meta["school_name"],
                                "school_short": pp_meta["school_short"],
                                "school_zh": pp_meta["school_zh"],
                                "past_papers_meta": pp_meta,
                                "platform": client.platform,
                                "platform_label": client.platform_label,
                                "is_polyu": pp_meta["school_id"] == "polyu",
                                "user_name": uinfo.get("name", username),
                                "courses": serialize_courses(courses, dl_dir),
                                "saved_profiles": app.config.get("saved_profiles", []),
                            }
                        )
                    except Exception as exc:
                        self._send_json({"error": str(exc)}, code=400)
                    return

                if parsed.path == "/api/browser-login":
                    if not app.browser_login_lock.acquire(blocking=False):
                        self._send_json({"error": "Browser sign-in window is already open."}, code=409)
                        return
                    try:
                        app.last_ping = time.time()
                        platform = (data.get("platform") or app.config.get("platform") or "auto").strip().lower()
                        url = (data.get("canvas_url") or app.config.get("canvas_url") or "").strip()
                        if not url:
                            raise ValueError("Please choose your university & platform (or enter your LMS URL).")
                        school_id = (data.get("school_id") or "").strip().lower() or infer_university_from_url(url)
                        custom_exam_url = (data.get("custom_exam_url") or "").strip()
                        username = (data.get("username") or "").strip()
                        password = data.get("password") or ""
                        intake = int(data.get("intake_year") or infer_intake_year(username))
                        dl_dir = ensure_accessible_download_dir(
                            data.get("download_dir") if "download_dir" in data else (app.config.get("download_dir") or "")
                        )

                        client, uinfo = browser_sso_login(url, platform=platform)
                        if username:
                            client.username = username
                        if password:
                            client.password = password
                        courses = client.get_courses(intake_year=intake)

                        app.config.update(
                            {
                                "school_id": school_id,
                                "custom_exam_url": custom_exam_url,
                                "platform": platform,
                                "canvas_url": url,
                                "intake_year": intake,
                                "download_dir": dl_dir,
                            }
                        )
                        _upsert_profile(school_id, client.platform, url, custom_exam_url)
                        save_config(app.config)

                        with app.lock:
                            app.client = client
                            app.courses = courses
                            app._preview_cache.clear()

                        pp_meta = get_past_papers_meta(school_id, custom_exam_url)
                        app.last_ping = time.time()
                        self._send_json(
                            {
                                "ok": True,
                                "school_id": pp_meta["school_id"],
                                "school_name": pp_meta["school_name"],
                                "school_short": pp_meta["school_short"],
                                "school_zh": pp_meta["school_zh"],
                                "past_papers_meta": pp_meta,
                                "platform": client.platform,
                                "platform_label": client.platform_label,
                                "is_polyu": pp_meta["school_id"] == "polyu",
                                "user_name": uinfo.get("name", username or "Student"),
                                "courses": serialize_courses(courses, dl_dir),
                                "saved_profiles": app.config.get("saved_profiles", []),
                            }
                        )
                    except Exception as exc:
                        self._send_json({"error": str(exc)}, code=400)
                    finally:
                        app.browser_login_lock.release()
                    return

                if parsed.path == "/api/logout":
                    with app.lock:
                        app.client = None
                        app.courses = []
                        app._preview_cache.clear()
                    app.config.update({"username": "", "password": "", "auto_login": False})
                    save_config(app.config)
                    self._send_json({"ok": True})
                    return

                if parsed.path == "/api/download":
                    try:
                        app._start_download_job(
                            course_ids=[str(x) for x in data.get("course_ids", [])],
                            categories=list(data.get("categories", CATEGORIES)),
                            download_dir=(data.get("download_dir") or app.config.get("download_dir", "")).strip(),
                            past_paper_options=data.get("past_paper_options") or {},
                            exclude_file_ids=data.get("exclude_file_ids") or {},
                            custom_targets=data.get("custom_targets") or {},
                            custom_filenames=data.get("custom_filenames") or {},
                            extra_folders=data.get("extra_folders") or {},
                            layout_preset=data.get("layout_preset"),
                            custom_layout=data.get("custom_layout"),
                            export_markdown=data.get("export_markdown"),
                            export_study_pack=data.get("export_study_pack"),
                            concurrency=data.get("concurrency"),
                            max_file_size_mb=data.get("max_file_size_mb"),
                        )
                        self._send_json({"ok": True})
                    except Exception as exc:
                        code_str = str(exc)
                        self._send_json(
                            {"error": code_str, "folder_required": code_str == "FOLDER_REQUIRED"},
                            code=400,
                        )
                    return

                if parsed.path == "/api/check-updates":
                    try:
                        app.last_ping = time.time()
                        req_ids = {str(x) for x in (data.get("course_ids") or [])}
                        cats = data.get("categories")
                        enabled_cats = set(cats) if cats is not None else set(CATEGORIES)
                        preset = data.get("layout_preset") or app.config.get("layout_preset") or "smart"
                        custom_lyt = sanitize_custom_layout(app.config.get("custom_layout"))
                        with app.lock:
                            cli = app.client
                            target_courses = [
                                c for c in app.courses if (not req_ids or str(c.course_id) in req_ids)
                            ]
                        if not cli:
                            raise RuntimeError("Please sign in first.")
                        dl_raw = (data.get("download_dir") or app.config.get("download_dir") or "").strip()
                        base = Path(dl_raw) if dl_raw else None
                        updates: Dict[str, dict] = {}
                        total_new = 0
                        for course in target_courses:
                            app.last_ping = time.time()
                            dl = CourseDownloader(
                                client=cli,
                                base_download_dir=base,
                                enabled_categories=enabled_cats,
                                layout_preset=preset,
                                custom_layout=custom_lyt,
                            )
                            rep = dl.preview_course(course, cached_items=None)
                            raw_items = rep.pop("_raw_items", None)
                            if raw_items is not None:
                                with app.lock:
                                    app._preview_cache[str(course.course_id)] = (time.time(), raw_items)
                            updates[str(course.course_id)] = {
                                "total_count": rep["total_count"],
                                "new_count": rep["new_count"],
                                "existing_count": rep["existing_count"],
                                "new_bytes": rep["new_bytes"],
                            }
                            total_new += int(rep["new_count"])
                        self._send_json({"ok": True, "updates": updates, "total_new": total_new})
                    except Exception as exc:
                        self._send_json({"error": str(exc)}, code=400)
                    return

                if parsed.path == "/api/export-ics":
                    try:
                        app.last_ping = time.time()
                        req_ids = {str(x) for x in (data.get("course_ids") or [])}
                        with app.lock:
                            cli = app.client
                            target_courses = [
                                c for c in app.courses if (not req_ids or str(c.course_id) in req_ids)
                            ]
                        if not cli:
                            raise RuntimeError("Please sign in first.")
                        all_deadlines: List[dict] = []
                        for course in target_courses:
                            try:
                                all_deadlines.extend(cli.fetch_course_deadlines(course))
                            except Exception:
                                continue
                        all_deadlines.sort(key=lambda d: d.get("due_at") or "")
                        uni = get_university(app.config.get("school_id") or "")
                        cal_title = f"{uni['short_name']} Course Deadlines" if uni["id"] != "custom" else "Course Deadlines"
                        ics_content = build_deadlines_ics(all_deadlines, cal_name=cal_title)
                        filename = sanitize_filename(f"{cal_title}.ics").replace(" ", "_")
                        saved_path = ""
                        dl_raw = (app.config.get("download_dir") or "").strip()
                        if dl_raw and all_deadlines:
                            try:
                                out_p = Path(dl_raw) / filename
                                out_p.parent.mkdir(parents=True, exist_ok=True)
                                out_p.write_text(ics_content, encoding="utf-8")
                                saved_path = str(out_p)
                            except Exception:
                                saved_path = ""
                        self._send_json(
                            {
                                "ok": True,
                                "filename": filename,
                                "count": len(all_deadlines),
                                "ics_content": ics_content,
                                "saved_path": saved_path,
                                "deadlines": all_deadlines[:100],
                            }
                        )
                    except Exception as exc:
                        self._send_json({"error": str(exc)}, code=400)
                    return

                if parsed.path == "/api/preview":
                    try:
                        app.last_ping = time.time()
                        cid = str(data.get("course_id") or "")
                        cats = data.get("categories")
                        enabled_cats = set(cats) if cats is not None else set(CATEGORIES)
                        preset = data.get("layout_preset") or app.config.get("layout_preset") or "smart"
                        if preset not in LAYOUT_PRESETS:
                            preset = "smart"
                        custom_lyt = (
                            sanitize_custom_layout(data.get("custom_layout"))
                            if isinstance(data.get("custom_layout"), dict)
                            else sanitize_custom_layout(app.config.get("custom_layout"))
                        )
                        force_refresh = bool(data.get("force_refresh", False))
                        with app.lock:
                            cli = app.client
                            course = next((c for c in app.courses if str(c.course_id) == cid), None)
                            cached_entry = None if force_refresh else app._preview_cache.get(cid)
                        if not cli or not course:
                            raise RuntimeError("Course not found or session expired.")
                        cached_items = None
                        if cached_entry and (time.time() - cached_entry[0]) < 600:
                            cached_items = cached_entry[1]
                        dl_raw = (data.get("download_dir") or app.config.get("download_dir") or "").strip()
                        base = Path(dl_raw) if dl_raw else None
                        dl = CourseDownloader(
                            client=cli,
                            base_download_dir=base,
                            enabled_categories=enabled_cats,
                            layout_preset=preset,
                            custom_layout=custom_lyt,
                        )
                        report = dl.preview_course(course, cached_items=cached_items)
                        raw_items = report.pop("_raw_items", None)
                        if raw_items is not None:
                            with app.lock:
                                app._preview_cache[cid] = (time.time(), raw_items)
                        app.last_ping = time.time()
                        self._send_json(report)
                    except Exception as exc:
                        self._send_json({"error": str(exc)}, code=400)
                    return

                if parsed.path == "/api/preferences":
                    try:
                        if "theme" in data and data["theme"] in ("light", "dark"):
                            app.config["theme"] = data["theme"]
                        if "lang" in data and data["lang"] in ("en", "zh"):
                            app.config["lang"] = data["lang"]
                        if "export_markdown" in data:
                            app.config["export_markdown"] = bool(data["export_markdown"])
                        if "export_study_pack" in data:
                            app.config["export_study_pack"] = bool(data["export_study_pack"])
                        if "concurrency" in data:
                            app.config["concurrency"] = max(1, min(4, int(data["concurrency"])))
                        if "max_file_size_mb" in data:
                            app.config["max_file_size_mb"] = max(0, int(data["max_file_size_mb"]))
                        if "layout_preset" in data and data["layout_preset"] in LAYOUT_PRESETS:
                            app.config["layout_preset"] = data["layout_preset"]
                        if isinstance(data.get("custom_layout"), dict):
                            app.config["custom_layout"] = sanitize_custom_layout(data["custom_layout"])
                        if "custom_exam_url" in data:
                            app.config["custom_exam_url"] = (data.get("custom_exam_url") or "").strip()
                        save_config(app.config)
                        self._send_json({"ok": True, "config": app.config})
                    except Exception as exc:
                        self._send_json({"error": str(exc)}, code=400)
                    return

                if parsed.path in ("/api/open-file", "/api/reveal-file", "/api/trash-file"):
                    try:
                        raw_p = (data.get("path") or "").strip()
                        if not raw_p:
                            raise ValueError("Missing file path.")
                        dl_raw = (app.config.get("download_dir") or "").strip()
                        if not dl_raw:
                            raise ValueError("Please choose a Save folder first.")
                        target = Path(raw_p).resolve()
                        base = Path(dl_raw).resolve()
                        if not target.exists():
                            raise FileNotFoundError("File or folder no longer exists on disk.")
                        try:
                            target.relative_to(base)
                        except ValueError:
                            raise PermissionError("Path must be inside your configured Save folder.")
                        if parsed.path == "/api/reveal-file":
                            subprocess.Popen(["explorer", "/select,", str(target)])
                        elif parsed.path == "/api/trash-file":
                            if not target.is_file():
                                raise ValueError("Only individual files can be moved to Recycle Bin.")
                            move_file_to_recycle_bin(target)
                        else:
                            os.startfile(str(target))
                        self._send_json({"ok": True})
                    except Exception as exc:
                        self._send_json({"error": str(exc)}, code=400)
                    return

                if parsed.path == "/api/cancel":
                    app.cancel_event.set()
                    with app.lock:
                        if app.status["running"]:
                            app.status["label"] = "Cancelling…"
                    app._append_log("Cancel requested — stopping immediately…")
                    self._send_json({"ok": True})
                    return

                if parsed.path == "/api/browse-folder":
                    if not app.browse_lock.acquire(blocking=False):
                        self._send_json({"error": "Folder dialog is already open."}, code=409)
                        return
                    try:
                        app.last_ping = time.time()
                        chosen = pick_folder_windows(data.get("current_dir") or app.config.get("download_dir", ""))
                        app.last_ping = time.time()
                        if chosen:
                            app.config["download_dir"] = chosen
                            save_config(app.config)
                            with app.lock:
                                serialized = serialize_courses(app.courses, chosen)
                            self._send_json({"path": chosen, "courses": serialized})
                        else:
                            self._send_json({"path": None})
                    except Exception as exc:
                        self._send_json({"error": str(exc)}, code=500)
                    finally:
                        app.browse_lock.release()
                    return

                if parsed.path == "/api/set-folder":
                    try:
                        raw_path = (data.get("path") or "").strip()
                        if not raw_path:
                            raise ValueError("Please enter a valid folder path.")
                        p = Path(raw_path)
                        drive_root = Path(p.anchor) if p.anchor else None
                        if drive_root and not drive_root.exists():
                            raise ValueError(f"Drive {p.anchor} does not exist on this PC.")
                        p.mkdir(parents=True, exist_ok=True)
                        resolved = str(p)
                        app.config["download_dir"] = resolved
                        save_config(app.config)
                        with app.lock:
                            serialized = serialize_courses(app.courses, resolved)
                        self._send_json({"path": resolved, "courses": serialized})
                    except Exception as exc:
                        self._send_json({"error": str(exc)}, code=400)
                    return

                if parsed.path == "/api/open-folder":
                    try:
                        raw_t = (data.get("path") or app.config.get("download_dir") or "").strip()
                        if not raw_t:
                            raise ValueError("Please choose a Save folder first.")
                        target = Path(raw_t)
                        target.mkdir(parents=True, exist_ok=True)
                        os.startfile(str(target))
                        self._send_json({"ok": True})
                    except Exception as exc:
                        self._send_json({"error": str(exc)}, code=400)
                    return

                self.send_error(404)

        return Handler

    def _launch_app_window(self, url: str) -> None:
        """Open a clean native standalone window via Edge or Chrome --app mode (built into Windows)."""
        profile_dir = Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir())) / "PolyUCanvasMaterials" / "app_profile"
        profile_dir.mkdir(parents=True, exist_ok=True)

        candidates = [
            Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
            Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
            Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
            Path(os.environ.get("LOCALAPPDATA", "")) / r"Google\Chrome\Application\chrome.exe",
        ]
        for exe_name in ("msedge", "chrome"):
            found_bin = shutil.which(exe_name)
            if found_bin:
                candidates.append(Path(found_bin))
        browser = next((p for p in candidates if p.is_file()), None)
        if browser:
            cmd = [
                str(browser),
                f"--app={url}",
                f"--user-data-dir={profile_dir}",
                "--window-size=1120,760",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-features=TranslateUI",
            ]
            self.browser_proc = subprocess.Popen(cmd)
        else:
            webbrowser.open(url)

    def _watchdog(self):
        while self.server:
            time.sleep(1.0)
            if not self.open_window:
                continue
            now = time.time()
            # Never terminate while a download, folder dialog, or browser sign-in is active
            if self.status["running"] or self.browse_lock.locked() or self.browser_login_lock.locked():
                self.last_ping = now
                continue
            # Clean shutdown shortly after the user explicitly closes the app window
            if self.shutdown_requested_at is not None and (now - self.shutdown_requested_at) > 4.0:
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return
            # Safety fallback only after 10 full minutes of complete silence after browser process exits
            # (prevents premature shutdown when Edge hands off to an existing instance or throttles background tabs)
            if self.browser_proc is not None and self.browser_proc.poll() is not None:
                if (now - self.last_ping) > 600.0:
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
                    return

    def run(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), self._make_handler())
        actual_port = self.server.server_address[1]
        url = f"http://127.0.0.1:{actual_port}/"

        if self.open_window:
            self._launch_app_window(url)
            threading.Thread(target=self._watchdog, daemon=True).start()
        else:
            print(f"SERVING {url}", flush=True)

        try:
            self.server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            self.server.server_close()


def run_cli_test(
    course_query: str,
    recycle_after: bool = False,
    output_dir: Optional[str] = None,
    pp_from: Optional[int] = None,
    pp_to: Optional[int] = None,
    platform: Optional[str] = None,
    url_override: Optional[str] = None,
) -> int:
    """Headless test runner for verifying login, course lookup, downloading, past papers, and optional cleanup."""
    cfg = load_config()
    target_url = url_override or cfg["canvas_url"]
    target_platform = platform or cfg.get("platform", "auto")
    client = create_lms_client(target_platform, target_url)
    client.login(cfg["username"], cfg["password"], log=print)
    courses = client.get_courses(intake_year=int(cfg.get("intake_year", 2025)))

    print("\n--- Layered Courses ---")
    by_sem: Dict[str, List[CourseInfo]] = {}
    for c in courses:
        by_sem.setdefault(c.semester_code, []).append(c)
    for sem, clist in by_sem.items():
        print(f"{sem}:")
        for c in clist:
            print(f"    - {c.display_name} (id={c.course_id}, raw={c.course_code})")

    q = course_query.lower()
    matched = [
        c for c in courses
        if q in c.short_code.lower() or q in c.display_name.lower() or q in c.course_code.lower()
    ]
    if not matched:
        print(f"No course matched query: {course_query}")
        return 1

    target = matched[0]
    save_base = Path(output_dir) if output_dir else Path(cfg["download_dir"])
    downloader = CourseDownloader(
        client=client,
        base_download_dir=save_base,
        log=print,
    )
    pp_range = (pp_from, pp_to) if (pp_from is not None and pp_to is not None) else None
    stats = downloader.download_course(target, past_papers_range=pp_range)
    print("\n--- Test Stats ---")
    print(json.dumps(stats, indent=2))
    print(f"Newly created paths ({len(downloader.created_paths)}):")
    for p in downloader.created_paths:
        print(f"  + {p}")

    if recycle_after:
        print("\n--- Moving newly created test paths to Recycle Bin ---")
        # Remove top-most newly created directories/files first to avoid redundant calls
        unique_top: List[Path] = []
        created_set = [p.resolve() for p in downloader.created_paths]
        for p in sorted(created_set, key=lambda x: len(x.parts)):
            if not any(parent in unique_top for parent in p.parents):
                unique_top.append(p)
        for p in unique_top:
            if p.exists():
                ok = send_to_recycle_bin(p)
                print(f"  Recycle Bin ({'OK' if ok else 'FAIL'}): {p}")
    return 0


def main():
    parser = argparse.ArgumentParser(description="CourseVault — Multi-LMS Course Materials Manager (Canvas, Blackboard, Moodle, D2L)")
    parser.add_argument("--test-course", help="Run headless download test for matching course code/name")
    parser.add_argument("--platform", default=None, help="LMS platform: auto, canvas, blackboard, moodle, d2l")
    parser.add_argument("--url", default=None, help="Override LMS base URL for --test-course")
    parser.add_argument("--output-dir", help="Override destination base directory for --test-course")
    parser.add_argument("--past-papers-from", type=int, default=None, help="Start year for PolyU Library past papers")
    parser.add_argument("--past-papers-to", type=int, default=None, help="End year for PolyU Library past papers")
    parser.add_argument("--dry-check-ide", help="Run a non-destructive IDE cleanup dry-check on a directory")
    parser.add_argument("--configure-workspace", help="Configure unified multi-language source root & VS Code settings (Java, Kotlin, Python, C/C++, Rust, JS/TS)")
    parser.add_argument("--fix-java-packages", help="Normalize Java package & internal import declarations under a unified Code/ source root")
    parser.add_argument(
        "--recycle-test-files",
        action="store_true",
        help="Move only newly created test files/folders to Recycle Bin after --test-course",
    )
    parser.add_argument("--serve-only", action="store_true", help="Start local web server without opening app window")
    parser.add_argument("--port", type=int, default=0, help="Optional port for web UI server")
    args = parser.parse_args()

    if args.dry_check_ide:
        rep = clean_ide_artifacts(Path(args.dry_check_ide), dry_run=True)
        print(json.dumps(rep, indent=2, ensure_ascii=False))
        sys.exit(0 if rep["safe"] else 2)

    if args.configure_workspace:
        rep = configure_code_workspace(Path(args.configure_workspace), sanitize_names=True)
        print(json.dumps(rep, indent=2, ensure_ascii=False))
        sys.exit(0)

    if args.fix_java_packages:
        rep = normalize_java_packages(Path(args.fix_java_packages), sanitize_names=True)
        print(json.dumps(rep, indent=2, ensure_ascii=False))
        sys.exit(0)

    if args.test_course:
        sys.exit(
            run_cli_test(
                args.test_course,
                recycle_after=args.recycle_test_files,
                output_dir=args.output_dir,
                pp_from=args.past_papers_from,
                pp_to=args.past_papers_to,
                platform=args.platform,
                url_override=args.url,
            )
        )

    DesktopWebApp(port=args.port, open_window=not args.serve_only).run()


if __name__ == "__main__":
    main()
