# CourseVault

> A zero-dependency desktop course materials manager for **Canvas**, **Blackboard Learn**, **Moodle**, and **D2L Brightspace** — featuring a multi-university Past Exam Papers engine, an interactive drag-and-drop pre-download Folder Planner, AI/NotebookLM Study Pack exports, `.ics` deadline calendars, multi-IDE workspace cleanup, and a bilingual **EN / 中文** interface.

![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B%20stdlib%20only-3776AB?logo=python&logoColor=white)
![Zero Dependencies](https://img.shields.io/badge/Dependencies-0%20pip%20packages-2f6b56)
![Platforms](https://img.shields.io/badge/LMS-Canvas%20%C2%B7%20Blackboard%20%C2%B7%20Moodle%20%C2%B7%20D2L-9e2622)
![License](https://img.shields.io/badge/License-MIT-575f65)

---

## Screenshots · 界面预览

| Ink Night Login · University & Platform Picker (墨夜 · 选校与平台确认) | Xuan Paper Workspace · School-Aware Past Papers & Sync Diff (宣纸 · 课程工作台) |
| :---: | :---: |
| ![Login School Picker](docs/screenshots/login-dark-zh.png) | ![HKU Workspace](docs/screenshots/workspace-hku-light.png) |

---

## Highlights · 核心特性

### 1. University Directory & School-Aware Past Exam Papers (22+ Universities + Custom)
- **Guided Sign-In Flow**: Pick your university first → choose your university's LMS platform → confirm your LMS URL and matched Past Exam Papers repository before signing in.
- **Pluggable Multi-University Exam Library Engine (`past_papers.py`)**:
  - **DSpace Classic & DSpace 7/8 REST** (`PolyUExamLibraryClient`, `DSpaceExamLibraryClient`) — supports PolyU, CUHK, CityUHK, HKBU, EdUHK, UofT TSpace, NTU DR-NTU, UCL, and any custom university DSpace URL.
  - **Public & Institutional Web Exam Banks** (`BerkeleyHKNExamClient`, `MITOCWExamClient`, `WebExamBankClient`) — supports HKU ExamBase, HKUST, Lingnan, UC Berkeley HKN, MIT OCW, Princeton Dept. Archives, Stanford, Harvard, Waterloo EngSoc, UBC, NUS DigitalGems, UNSW, UniMelb, and Imperial.
  - Clearly displays **which university's exam library** is active inside the Account card and on every course's Past Papers toggle.
- **Browser SSO / 2FA Support**: Built-in pure-Python Edge/Chrome CDP helper for Microsoft Entra ID, Duo 2FA, Okta, Shibboleth, ADFS, and CAS.
- **Saved Multi-School Profiles**: 1-click chips on the sign-in screen to switch between campuses or LMS platforms.

### 2. Interactive Drag-and-Drop Folder Planner & Custom Layout Studio
- **Zero-Download Preview**: Inspect every file's destination folder, size, and `New / Saved` status before downloading a single byte.
- **Drag-and-Drop & Accessible Reassignment**: Drag files onto folders in the collapsible hierarchical folder tree (with spring-loaded auto-expand) or onto folder cards, use the inline Move menu, Batch Move checked files, Undo, or Reset to Suggested.
- **Create Custom Folders**: Click `+ New folder` right inside Preview (supports nested paths like `Midterm Prep/Formula Sheets`); custom folders are created on disk even when empty.
- **Inline File Rename (`✎`)**: Rename any file in Preview before it hits disk (original extension preserved automatically).
- **5 Live Layout Presets + JSON Templates**: Switch live between `Suggested`, `01_Numbered`, `By Module`, `Flat`, and `Custom` — and export/import custom folder layouts as `.json`.
- **File-Type Quick Filters**: Filter previewed materials by `All`, `PDF`, `Slides`, `Code`, or `Archives`.

### 3. Smart Sync, Study Exports & Local Study Library (本地书阁)
- **User-Chosen Save Folder**: No hardcoded default directory—choose any folder on your PC via the native Windows folder picker.
- **Sync Diff (`Check updates`)**: Scans enrolled courses against your local archive and lights up `+N new` badges on courses with freshly uploaded files.
- **Calendar Deadlines Export (`Deadlines .ics`)**: Exports assignment and quiz due dates as standards-compliant RFC 5545 `.ics` files (with 24-hour reminders) for Apple Calendar, Google Calendar, or Outlook.
- **Rich Markdown & AI / NotebookLM Study Packs**: Automatically archives Course Syllabus, Announcements, Assignment Instructions, Canvas Wiki Pages, Discussions, `Course_Index.md`, and a combined `NotebookLM_Study_Pack.md` dossier.
- **Smart Code, Multi-Language Workspace Config & Multi-IDE Cleanup**: Unpacks `.zip / .jar / .tar.* / .7z / .rar`, organizes code under one unified `Code/` root (`Code/{Lecture, Lab, Tutorial, Assignment}/<Unit>`), applies language-aware naming (strict identifiers for Java/Kotlin/Python/Scala; preserves kebab-case & `.d.ts` for JS/TS/Web/C/C++/Go/Rust), protects self-managed build projects (`pom.xml`, `build.gradle`, `package.json`, `Cargo.toml`, `go.mod`, `CMakeLists.txt`, `Makefile`, `pyproject.toml`, `*.csproj`), syncs standalone Java/Kotlin `package` & `import` declarations and C/C++ `#include` header renames, generates tailored `.vscode/settings.json` at both `<Course Root>` and `Code/` (`java.project.sourcePaths`, `python.analysis.extraPaths` + `PYTHONPATH`, `C_Cpp.default.includePath`, `rust-analyzer.linkedProjects`), strips nested IDE junk, and writes a consolidated `Code/.gitignore`.
- **Local Study Library & SHA-256 Duplicate Finder**: Search across all downloaded courses, open or reveal files in Explorer, and safely move exact SHA-256 duplicate files to the Recycle Bin.
- **Resilient & Safe**: Up to 3× concurrent downloads with exponential backoff on HTTP 429/5xx, large-file skip filter (`50 / 100 / 250 MB`), Windows `MAX_PATH` (>235 char) filename protection, instant Cancel, and a structured mineral-pigment Activity Logger (`墨录`).

---

## Supported Universities (Built-in Registry)

| Region | Universities | LMS Platforms |
| :--- | :--- | :--- |
| **Hong Kong** | PolyU, HKU, CUHK, HKUST, CityUHK, HKBU, Lingnan, EdUHK | Canvas, Blackboard, Moodle |
| **North America** | Princeton, MIT, UC Berkeley, Stanford, Harvard, UofT, Waterloo, UBC | Canvas, D2L Brightspace |
| **Asia-Pacific** | NUS, NTU, UNSW Sydney, University of Melbourne | Canvas, Blackboard, Moodle |
| **United Kingdom** | Imperial College London, UCL | Blackboard, Moodle |
| **Worldwide** | **Other / Custom University** (any LMS URL + optional custom exam repo URL) | Auto, Canvas, Blackboard, Moodle, D2L |

---

## Quick Start · 快速开始

**Zero `pip install` needed** — runs entirely on the Python 3.9+ standard library!

```bash
git clone https://github.com/ricecover/CourseVault.git
cd CourseVault
python canvas_downloader.py
```

### Windows One-Click Launch
- Double-click `Start CourseVault.bat` to launch directly as a clean standalone Edge/Chrome app window.
- Optional: run `Create Desktop Shortcut.bat` once to add a `CourseVault` desktop shortcut.

### Headless CLI Mode
```bash
# Dry-check redundant IDE files inside an existing Code folder (non-destructive)
python canvas_downloader.py --dry-check-ide "/path/to/Course/Code"

# Configure unified multi-language source root & VS Code settings (Java, Kotlin, Python, C/C++, Rust, JS/TS)
python canvas_downloader.py --configure-workspace "/path/to/Course"

# Unify Java package & internal import declarations under an existing Code/ folder
python canvas_downloader.py --fix-java-packages "/path/to/Course/Code"

# Run local server only (without auto-opening a browser window)
python canvas_downloader.py --serve-only --port 8765
```

---

## Architecture

```text
CourseVault/
├── canvas_downloader.py   # Local HTTP app server, layout presets, organizer, IDE cleanup, .ics & Study Packs
├── lms_clients.py         # Zero-dependency Canvas, Blackboard, Moodle, D2L clients + CDP browser SSO
├── past_papers.py         # 22+ University directory + DSpace / Web / HKN / MIT OCW past-paper adapters
├── ui.html                # Single-file desktop UI (Light & Dark themes, EN / 中文)
├── app_icon.ico           # Desktop application icon
├── Start CourseVault.bat
├── Create Desktop Shortcut.bat
└── docs/screenshots/      # Clean UI preview screenshots
```

---

## Privacy & Security

- **100% Local-First**: Your credentials never leave your machine and connect directly to your university's LMS and library servers.
- **No Cloud Telemetry**: Zero analytics, zero third-party backends, zero external pip packages.
- Local `config.json` and `sync_history.json` are strictly excluded by `.gitignore`.

---

## Contributing

Want to add your university or improve an exam repository adapter? See [CONTRIBUTING.md](CONTRIBUTING.md) — adding a university takes just a few lines in `past_papers.py`!

## License

MIT License — see [LICENSE](LICENSE).
