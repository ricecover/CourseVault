# Changelog

## v4.0 — Multi-University Exam Engine, User-Chosen Storage & Smart Study Suite
- **Unified Java Source Root & VS Code IDE Config (`resolve_java_source_root`, `write_unified_java_ide_config`, `normalize_java_packages`)**: Unifies `Code/` as a single authoritative Java Sources Root—auto-writing `.vscode/settings.json` (`java.project.sourcePaths` / `outputPath` / `referencedLibraries`) in both `<Course Root>` and `<Course Root>/Code` so VS Code / Eclipse JDT.LS never guesses fragmented subfolder source roots; hoisting `package` declarations above leading `/** Javadoc */`, aligning `public class` filename casing on Windows NTFS, resolving `src/`↔`test/` sibling `import`s, protecting self-managed Maven/Gradle sub-projects, and stripping boilerplate `META-INF/MANIFEST.MF` wrappers from source `.jar`s.
- **University Selector & Confirmation Flow**: Guided Sign-In with 22+ built-in universities across Hong Kong, North America, Asia-Pacific, and the UK (plus Custom University), dynamic platform picker, confirmation card, and 1-click saved profiles.
- **Multi-University Past Exam Papers Engine (`past_papers.py`)**: Replaced PolyU-only downloader with pluggable adapters (`PolyUExamLibraryClient`, `DSpaceExamLibraryClient` supporting DSpace Classic + DSpace 7/8 REST, `BerkeleyHKNExamClient`, `MITOCWExamClient`, `WebExamBankClient`) and live Post-Login Past Papers source attribution.
- **User-Chosen Save Folder**: Removed hardcoded default `D:\UniversityMaterials`; users explicitly choose their destination folder on their PC via the native folder picker.
- **Sync Diff (`Check updates`)**: Scan courses against local folders and show `+N new` pills on updated courses.
- **Calendar Deadlines Export (`.ics`)**: Pure-Python RFC 5545 generator exporting Canvas & Blackboard due dates with 24-hour reminders.
- **Rich Archiving & AI Study Packs**: Added Canvas Wiki Pages (`Pages/*.md`), Discussions (`Discussions.md`), and combined `NotebookLM_Study_Pack.md` export.
- **Planner File-Type Quick Filters**: Added `All / PDF / Slides / Code / Archives` filter chips inside the Interactive Folder Planner.

## v3.1 — Interactive Drag-and-Drop Folder Planner & Self-Critique Polish
- **2-Pane Interactive Visual Folder Planner**: Collapsible hierarchical folder tree with spring-loaded drag auto-expand, drag-and-drop file reassignment, accessible Move dropdown, batch move, multi-level Undo/Reset, custom folder creation, and per-course saved plans.
- **5 Folder Layout Presets + Custom Layout Studio**: `Suggested`, `01_Numbered`, `By Module`, `Flat`, and `Custom` with live switching and JSON template export/import.
- **Inline File Rename (`✎`)**, **SHA-256 Duplicate Finder** (safe Recycle Bin cleanup), **Max File Size Skip Filter**, and **Windows `MAX_PATH` Protection**.

## v2.0 — 水墨书斋 UI, Local Study Library & Multi-LMS Engine
- Added **Blackboard Learn**, **Moodle**, and **D2L Brightspace** alongside **Canvas** with built-in Edge/Chrome CDP Browser SSO.
- Redesigned full UI & Activity Logger (`墨录`) in **水墨风 (Chinese Ink-Wash)** dual themes (**宣纸 Light** & **墨夜 Dark**) + **EN / 中文** bilingual switch.
- Added **Local Study Library (本地书阁)**, concurrent 3× downloads with HTTP 429/5xx retry, and Markdown exports (`Course_Syllabus.md`, `Announcements.md`, `Course_Index.md`).

## v1.0 — Core Smart Organizer & Multi-IDE Cleanup
- Smart course material categorization (`Course Info & Syllabus`, `Lecture Notes`, `Lab Notes`, `Tutorial Notes`, `Assignments`, `Revision & Exam Papers`, `Past Papers`, `Code`, `Other Materials`).
- Automatic multi-file unit grouping (`Assignment 1/`, `Tutorial 2/`, etc.), `Code/{Lecture, Lab, Tutorial, Assignment}` division, and recursive multi-IDE junk cleanup with consolidated `Code/.gitignore`.
