CourseVault — Multi-LMS Course Materials Manager (v4.0)
(Canvas · Blackboard · Moodle · D2L · 22+ Universities)
=====================================================================
No Python, IDE, or setup required! Everything needed is included in this folder.

Supported Platforms:
- Canvas LMS       (PolyU, HKUST, CityU, Princeton, MIT, UC Berkeley, Stanford, Harvard, UofT, UBC, NUS, UniMelb, *.instructure.com)
- Blackboard Learn (PolyU, CUHK, NTU, Imperial, *.blackboard.com)
- Moodle           (HKU, HKBU, Lingnan, EdUHK, UNSW, UCL, *.moodlecloud.com)
- D2L Brightspace  (Waterloo LEARN, *.brightspace.com)
- Plus Other / Custom University (any LMS URL + optional custom exam library URL)

How to use:
1. Unzip this entire folder anywhere on your Windows PC.
2. Double-click "Start CourseVault.bat" to open the app.
   (Optional: double-click "Create Desktop Shortcut.bat" once to put an icon on your Desktop.)
3. On the sign-in screen:
   - Step 1: Select your University / School (or choose "Other / Custom University").
   - Step 2: Select your school's LMS Platform and review the confirmation card (showing your
     LMS URL and matched university Past Papers repository).
   - Step 3: Sign in with your username & password, OR click "Sign in via browser" if your school
     uses Microsoft Entra, Duo 2FA, or Okta.
4. Click "Browse…" in the Save folder box to choose where on your PC to save course materials.
   (No default path is hardcoded—you choose your exact destination folder.)
5. Click "Preview" on any course to open the Interactive Drag-and-Drop Folder Planner, click
   "Check updates" to see newly uploaded files, click "Deadlines .ics" to export assignment due
   dates to your calendar, or select courses and click "Download selected".

Key Features (v4.0):
- University Selector & School-Aware Past Exam Papers Engine:
  * Supports 22+ built-in universities plus custom DSpace/web exam repositories.
  * Automatically matches your selected university's own Past Exam Papers library (e.g., PolyU
    Library, HKU ExamBase, CUHK Exam Papers, CityU, HKBU, UofT TSpace, UC Berkeley HKN, MIT OCW,
    Princeton Dept. Archives, NUS DigitalGems, Waterloo EngSoc, NTU DR-NTU, UCL) and displays
    the exact exam library source right inside your workspace.
- Interactive Drag-and-Drop Folder Planner & 5 Layout Presets:
  * Preview every file's destination folder before downloading, drag and drop files onto folders
    in the collapsible hierarchy tree, create custom folders, rename files inline before saving,
    filter by file type (All / PDF / Slides / Code / Archives), and customize/export/import
    folder layouts as JSON.
- Smart Sync Diff & Calendar Deadlines Export:
  * Click "Check updates" to scan courses against your local archive and highlight "+N new" files.
  * Export assignment & quiz deadlines as standards-compliant .ics files (Apple/Google/Outlook).
- AI / NotebookLM Study Packs & Rich Markdown Archiving:
  * Archives Course Syllabus, Announcements, Assignment Instructions, Course Wiki Pages,
    Discussion Topics, Course_Index.md, and a combined NotebookLM_Study_Pack.md dossier.
- Local Study Library (本地书阁) & SHA-256 Duplicate Finder:
  * Instant cross-course search across all downloaded files + exact SHA-256 duplicate cleanup
    to the Windows Recycle Bin.
- Multi-IDE Cleanup, Fast 3x Concurrency, Large-File Skip Filter, Windows MAX_PATH Guard,
  水墨风 Dual Themes (宣纸 Light / 墨夜 Dark), and EN / 中文 Bilingual UI.

Privacy:
- Your credentials stay strictly on your own computer (local config.json) only when "Remember me"
  is checked, and connect directly to your university's LMS.
