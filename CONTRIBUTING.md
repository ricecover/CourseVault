# Contributing to Inkwell Course Archive

Contributions are warmly welcome! Because this project has **zero external pip dependencies**, all code must run on the Python 3.9+ standard library.

## Adding Your University

Adding a new university to the built-in sign-in selector and Past Exam Papers engine is simple:

1. Open `past_papers.py` and add an entry to `UNIVERSITIES`:
   ```python
   {
       "id": "yourschool",
       "name": "Your University Name",
       "short_name": "YUN",
       "zh_name": "你的大学 (YUN)",
       "region": "North America",  # Hong Kong | North America | Asia-Pacific | United Kingdom
       "domains": ["yourschool.edu"],
       "platforms": [
           {"platform": "canvas", "label": "Canvas", "url": "https://canvas.yourschool.edu/"},
       ],
       "past_papers": {
           "supported": True,
           "engine": "dspace_generic",  # polyu_dspace | dspace_generic | web_exam_bank | berkeley_hkn | mit_ocw
           "source_name": "Your University Exam Repository",
           "source_name_zh": "你的大学历年试卷库",
           "url": "https://exam.lib.yourschool.edu",
           "auth_mode": "sso_or_credentials",
           "note": "Brief note about login requirements or coverage.",
       },
   }
   ```
2. Verify Python syntax compiles cleanly:
   ```bash
   python -m py_compile lms_clients.py past_papers.py canvas_downloader.py
   ```
3. Never commit personal `config.json`, `sync_history.json`, credentials, or private student data.
4. Open a Pull Request describing the university & LMS platform you tested!
