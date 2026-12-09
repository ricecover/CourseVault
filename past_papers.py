#!/usr/bin/env python3
"""
University Registry & Multi-University Past Exam Papers Engine (Zero External Dependencies)
-------------------------------------------------------------------------------------------
Provides:
  1. A curated directory of 22+ universities (Hong Kong, North America, Asia-Pacific, UK)
     plus Custom / Other University support, mapping each school to its real LMS platform(s),
     LMS URL(s), and institutional Past Exam Papers repository.
  2. A pluggable multi-university Past Papers downloader architecture:
       - PolyUExamLibraryClient   (PolyU DSpace + EZproxy/Shibboleth — live verified)
       - DSpaceExamLibraryClient  (DSpace Classic & DSpace 7/8 REST: CUHK, CityU, HKBU,
                                   UofT TSpace, NTU DR-NTU, UCL, or any custom DSpace URL)
       - BerkeleyHKNExamClient    (UC Berkeley HKN public EECS exam archive)
       - WebExamBankClient        (MIT OCW, HKU ExamBase, Princeton Math Archive,
                                   NUS DigitalGems, Waterloo EngSoc, UniMelb, etc.)
"""

from __future__ import annotations

from dataclasses import dataclass
import html as html_lib
import http.cookiejar
import json
from pathlib import Path
import re
import threading
from typing import Callable, Dict, List, Optional, Set, Tuple
import urllib.error
import urllib.parse
import urllib.request

from lms_clients import (
    CourseInfo,
    DownloadCancelledError,
    USER_AGENT,
    sanitize_filename,
)


# ---------------------------------------------------------------------------
# University Directory
# ---------------------------------------------------------------------------

UNIVERSITIES: List[dict] = [
    # --- Hong Kong ---
    {
        "id": "polyu",
        "name": "The Hong Kong Polytechnic University",
        "short_name": "PolyU",
        "zh_name": "香港理工大学 (PolyU)",
        "region": "Hong Kong",
        "domains": ["polyu.edu.hk"],
        "platforms": [
            {"platform": "canvas", "label": "Canvas", "url": "https://canvas.polyu.edu.hk/"},
            {"platform": "blackboard", "label": "Blackboard Learn", "url": "https://learn.polyu.edu.hk/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "polyu_dspace",
            "source_name": "PolyU Library Examination Paper Database",
            "source_name_zh": "香港理工大学图书馆历年试卷库",
            "url": "https://exam.lib.polyu.edu.hk",
            "auth_mode": "credentials",
            "note": "Searches PolyU Library DSpace & downloads PDFs automatically via EZproxy/Shibboleth.",
        },
    },
    {
        "id": "hku",
        "name": "The University of Hong Kong",
        "short_name": "HKU",
        "zh_name": "香港大学 (HKU)",
        "region": "Hong Kong",
        "domains": ["hku.hk"],
        "platforms": [
            {"platform": "moodle", "label": "HKU Moodle", "url": "https://moodle.hku.hk/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "web_exam_bank",
            "source_name": "HKU Libraries ExamBase",
            "source_name_zh": "香港大学图书馆 ExamBase 试卷库",
            "url": "https://exambase.lib.hku.hk",
            "search_template": "https://exambase.lib.hku.hk/search?q={code}",
            "auth_mode": "sso_or_credentials",
            "note": "Searches HKU ExamBase using your HKU Portal session / credentials.",
        },
    },
    {
        "id": "cuhk",
        "name": "The Chinese University of Hong Kong",
        "short_name": "CUHK",
        "zh_name": "香港中文大学 (CUHK)",
        "region": "Hong Kong",
        "domains": ["cuhk.edu.hk"],
        "platforms": [
            {"platform": "blackboard", "label": "CUHK Blackboard", "url": "https://blackboard.cuhk.edu.hk/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "dspace_generic",
            "source_name": "CUHK Library Examination Papers Database",
            "source_name_zh": "香港中文大学图书馆试卷库",
            "url": "https://exam.lib.cuhk.edu.hk",
            "auth_mode": "sso_or_credentials",
            "note": "Searches CUHK Examination Papers repository by course code & year range.",
        },
    },
    {
        "id": "hkust",
        "name": "Hong Kong University of Science and Technology",
        "short_name": "HKUST",
        "zh_name": "香港科技大学 (HKUST)",
        "region": "Hong Kong",
        "domains": ["ust.hk", "hkust.edu.hk"],
        "platforms": [
            {"platform": "canvas", "label": "HKUST Canvas", "url": "https://canvas.ust.hk/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "web_exam_bank",
            "source_name": "HKUST Library Course Reserves & Exam Archive",
            "source_name_zh": "香港科技大学图书馆试卷与课程资料库",
            "url": "https://lbdiscover.ust.hk",
            "search_template": "https://lbdiscover.ust.hk/discovery/search?query=any,contains,{code}%20examination",
            "auth_mode": "sso_or_credentials",
            "note": "Searches HKUST Library exam resources by course code.",
        },
    },
    {
        "id": "cityu",
        "name": "City University of Hong Kong",
        "short_name": "CityUHK",
        "zh_name": "香港城市大学 (CityUHK)",
        "region": "Hong Kong",
        "domains": ["cityu.edu.hk"],
        "platforms": [
            {"platform": "canvas", "label": "CityU Canvas", "url": "https://canvas.cityu.edu.hk/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "dspace_generic",
            "source_name": "CityU Library Examination Papers Online",
            "source_name_zh": "香港城市大学图书馆历年试卷库",
            "url": "https://lbexam.cityu.edu.hk",
            "auth_mode": "sso_or_credentials",
            "note": "Searches CityU Examination Papers Online using your CityU EID session.",
        },
    },
    {
        "id": "hkbu",
        "name": "Hong Kong Baptist University",
        "short_name": "HKBU",
        "zh_name": "香港浸会大学 (HKBU)",
        "region": "Hong Kong",
        "domains": ["hkbu.edu.hk"],
        "platforms": [
            {"platform": "moodle", "label": "BU Moodle (BUElearning)", "url": "https://buelearning.hkbu.edu.hk/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "dspace_generic",
            "source_name": "HKBU Library Examination Papers Database",
            "source_name_zh": "香港浸会大学图书馆历年试卷库",
            "url": "https://epaper.lib.hkbu.edu.hk",
            "auth_mode": "sso_or_credentials",
            "note": "Searches HKBU Library Examination Papers Database by course code.",
        },
    },
    {
        "id": "ln",
        "name": "Lingnan University",
        "short_name": "Lingnan",
        "zh_name": "岭南大学 (Lingnan)",
        "region": "Hong Kong",
        "domains": ["ln.edu.hk"],
        "platforms": [
            {"platform": "moodle", "label": "Lingnan Moodle", "url": "https://moodle.ln.edu.hk/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "web_exam_bank",
            "source_name": "Lingnan Library Digital Commons Exam Archive",
            "source_name_zh": "岭南大学图书馆试卷库",
            "url": "https://commons.ln.edu.hk",
            "search_template": "https://commons.ln.edu.hk/do/search/?q={code}%20exam",
            "auth_mode": "sso_or_credentials",
            "note": "Searches Lingnan Digital Commons for past exam papers.",
        },
    },
    {
        "id": "eduhk",
        "name": "The Education University of Hong Kong",
        "short_name": "EdUHK",
        "zh_name": "香港教育大学 (EdUHK)",
        "region": "Hong Kong",
        "domains": ["eduhk.hk"],
        "platforms": [
            {"platform": "moodle", "label": "EdUHK Moodle", "url": "https://moodle.eduhk.hk/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "dspace_generic",
            "source_name": "EdUHK Library Examination Papers Repository",
            "source_name_zh": "香港教育大学图书馆试卷库",
            "url": "https://repository.eduhk.hk",
            "auth_mode": "sso_or_credentials",
            "note": "Searches EdUHK Library institutional repository by course code.",
        },
    },
    # --- North America ---
    {
        "id": "princeton",
        "name": "Princeton University",
        "short_name": "Princeton",
        "zh_name": "普林斯顿大学 (Princeton)",
        "region": "North America",
        "domains": ["princeton.edu"],
        "platforms": [
            {"platform": "canvas", "label": "Princeton Canvas", "url": "https://canvas.princeton.edu/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "web_exam_bank",
            "source_name": "Princeton Dept. Exam Archives (Math / CS)",
            "source_name_zh": "普林斯顿大学院系历年试卷库",
            "url": "https://www.math.princeton.edu/undergraduate/exams",
            "search_template": "https://www.math.princeton.edu/undergraduate/exams",
            "auth_mode": "public_or_sso",
            "note": "Searches Princeton departmental past exam archives (e.g. Math MAT courses).",
        },
    },
    {
        "id": "mit",
        "name": "Massachusetts Institute of Technology",
        "short_name": "MIT",
        "zh_name": "麻省理工学院 (MIT)",
        "region": "North America",
        "domains": ["mit.edu"],
        "platforms": [
            {"platform": "canvas", "label": "MIT Canvas", "url": "https://canvas.mit.edu/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "mit_ocw",
            "source_name": "MIT OpenCourseWare Exam Archive",
            "source_name_zh": "MIT OpenCourseWare 历年试题库",
            "url": "https://ocw.mit.edu",
            "auth_mode": "public",
            "note": "Searches public MIT OpenCourseWare past midterms, finals & solutions by course number.",
        },
    },
    {
        "id": "berkeley",
        "name": "University of California, Berkeley",
        "short_name": "UC Berkeley",
        "zh_name": "加州大学伯克利分校 (UC Berkeley)",
        "region": "North America",
        "domains": ["berkeley.edu"],
        "platforms": [
            {"platform": "canvas", "label": "bCourses (Canvas)", "url": "https://bcourses.berkeley.edu/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "berkeley_hkn",
            "source_name": "UC Berkeley HKN Exam Archive",
            "source_name_zh": "UC Berkeley HKN 历年试题库",
            "url": "https://hkn.eecs.berkeley.edu/exams",
            "auth_mode": "public",
            "note": "Downloads public CS/EE/EECS midterms, finals & solutions directly from HKN.",
        },
    },
    {
        "id": "stanford",
        "name": "Stanford University",
        "short_name": "Stanford",
        "zh_name": "斯坦福大学 (Stanford)",
        "region": "North America",
        "domains": ["stanford.edu"],
        "platforms": [
            {"platform": "canvas", "label": "Stanford Canvas", "url": "https://canvas.stanford.edu/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "web_exam_bank",
            "source_name": "Stanford Digital Repository & Course Archives",
            "source_name_zh": "斯坦福大学数字资料与试题库",
            "url": "https://searchworks.stanford.edu",
            "search_template": "https://searchworks.stanford.edu/?q={code}+exam",
            "auth_mode": "public_or_sso",
            "note": "Searches Stanford Digital Repository & public course archives by course code.",
        },
    },
    {
        "id": "harvard",
        "name": "Harvard University",
        "short_name": "Harvard",
        "zh_name": "哈佛大学 (Harvard)",
        "region": "North America",
        "domains": ["harvard.edu"],
        "platforms": [
            {"platform": "canvas", "label": "Harvard Canvas", "url": "https://canvas.harvard.edu/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "web_exam_bank",
            "source_name": "Harvard Library & Course Exam Archives",
            "source_name_zh": "哈佛大学图书馆与课程试卷库",
            "url": "https://dash.harvard.edu",
            "search_template": "https://dash.harvard.edu/discover?query={code}+exam",
            "auth_mode": "public_or_sso",
            "note": "Searches Harvard DASH & course archives by course code.",
        },
    },
    {
        "id": "uoft",
        "name": "University of Toronto",
        "short_name": "UofT",
        "zh_name": "多伦多大学 (UofT)",
        "region": "North America",
        "domains": ["utoronto.ca"],
        "platforms": [
            {"platform": "canvas", "label": "Quercus (Canvas)", "url": "https://q.utoronto.ca/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "dspace_generic",
            "source_name": "UofT Libraries TSpace Past Exams",
            "source_name_zh": "多伦多大学图书馆 TSpace 历年试卷库",
            "url": "https://tspace.library.utoronto.ca",
            "auth_mode": "sso_or_credentials",
            "note": "Searches UofT TSpace DSpace repository (UTORid required for restricted papers).",
        },
    },
    {
        "id": "uwaterloo",
        "name": "University of Waterloo",
        "short_name": "Waterloo",
        "zh_name": "滑铁卢大学 (Waterloo)",
        "region": "North America",
        "domains": ["uwaterloo.ca"],
        "platforms": [
            {"platform": "d2l", "label": "Waterloo LEARN (D2L)", "url": "https://learn.uwaterloo.ca/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "web_exam_bank",
            "source_name": "Waterloo EngSoc / MathSoc Exam Bank",
            "source_name_zh": "滑铁卢大学 EngSoc / MathSoc 试题库",
            "url": "https://engsoc.uwaterloo.ca/resources/exam-bank/",
            "search_template": "https://engsoc.uwaterloo.ca/resources/exam-bank/?q={code}",
            "auth_mode": "sso_or_credentials",
            "note": "Searches Waterloo EngSoc exam bank for past midterms and finals.",
        },
    },
    {
        "id": "ubc",
        "name": "University of British Columbia",
        "short_name": "UBC",
        "zh_name": "不列颠哥伦比亚大学 (UBC)",
        "region": "North America",
        "domains": ["ubc.ca"],
        "platforms": [
            {"platform": "canvas", "label": "UBC Canvas", "url": "https://canvas.ubc.ca/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "web_exam_bank",
            "source_name": "UBC Math / Library Past Exam Archive",
            "source_name_zh": "UBC 院系与图书馆历年试卷库",
            "url": "https://www.math.ubc.ca/undergraduate/advising-and-resources/past-exams",
            "search_template": "https://www.math.ubc.ca/undergraduate/advising-and-resources/past-exams",
            "auth_mode": "public_or_sso",
            "note": "Searches UBC past exam archives by course code.",
        },
    },
    # --- Singapore & Asia-Pacific ---
    {
        "id": "nus",
        "name": "National University of Singapore",
        "short_name": "NUS",
        "zh_name": "新加坡国立大学 (NUS)",
        "region": "Asia-Pacific",
        "domains": ["nus.edu.sg"],
        "platforms": [
            {"platform": "canvas", "label": "NUS Canvas", "url": "https://canvas.nus.edu.sg/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "web_exam_bank",
            "source_name": "NUS Libraries DigitalGems Exam Papers",
            "source_name_zh": "新加坡国立大学图书馆 DigitalGems 试卷库",
            "url": "https://digitalgems.nus.edu.sg/browse/collection/31",
            "search_template": "https://digitalgems.nus.edu.sg/search?q={code}",
            "auth_mode": "sso_or_credentials",
            "note": "Searches NUS DigitalGems Exam Papers collection (NUSNET login required).",
        },
    },
    {
        "id": "ntu",
        "name": "Nanyang Technological University",
        "short_name": "NTU",
        "zh_name": "南洋理工大学 (NTU)",
        "region": "Asia-Pacific",
        "domains": ["ntu.edu.sg"],
        "platforms": [
            {"platform": "blackboard", "label": "NTULearn (Blackboard)", "url": "https://ntulearn.ntu.edu.sg/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "dspace_generic",
            "source_name": "NTU Libraries Exam Papers (DR-NTU)",
            "source_name_zh": "南洋理工大学图书馆 DR-NTU 试卷库",
            "url": "https://dr.ntu.edu.sg",
            "auth_mode": "sso_or_credentials",
            "note": "Searches DR-NTU DSpace repository by course code & year range.",
        },
    },
    {
        "id": "unsw",
        "name": "UNSW Sydney",
        "short_name": "UNSW",
        "zh_name": "新南威尔士大学 (UNSW)",
        "region": "Asia-Pacific",
        "domains": ["unsw.edu.au"],
        "platforms": [
            {"platform": "moodle", "label": "UNSW Moodle", "url": "https://moodle.telt.unsw.edu.au/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "web_exam_bank",
            "source_name": "UNSW Library Past Exam Papers",
            "source_name_zh": "UNSW 图书馆历年试卷库",
            "url": "https://www.library.unsw.edu.au/study/information-resources/past-exam-papers",
            "search_template": "https://www.library.unsw.edu.au/search?q={code}+exam",
            "auth_mode": "sso_or_credentials",
            "note": "Searches UNSW Library past exam papers using zID session.",
        },
    },
    {
        "id": "unimelb",
        "name": "The University of Melbourne",
        "short_name": "UniMelb",
        "zh_name": "墨尔本大学 (UniMelb)",
        "region": "Asia-Pacific",
        "domains": ["unimelb.edu.au"],
        "platforms": [
            {"platform": "canvas", "label": "UniMelb Canvas", "url": "https://canvas.lms.unimelb.edu.au/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "web_exam_bank",
            "source_name": "University of Melbourne Library Exam Papers",
            "source_name_zh": "墨尔本大学图书馆历年试卷库",
            "url": "https://exams.lib.unimelb.edu.au",
            "search_template": "https://exams.lib.unimelb.edu.au/search?q={code}",
            "auth_mode": "sso_or_credentials",
            "note": "Searches UniMelb Library Exam Papers archive by subject code.",
        },
    },
    # --- United Kingdom ---
    {
        "id": "imperial",
        "name": "Imperial College London",
        "short_name": "Imperial",
        "zh_name": "帝国理工学院 (Imperial)",
        "region": "United Kingdom",
        "domains": ["imperial.ac.uk"],
        "platforms": [
            {"platform": "blackboard", "label": "Imperial Blackboard", "url": "https://bb.imperial.ac.uk/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "web_exam_bank",
            "source_name": "Imperial College Library Past Exam Papers",
            "source_name_zh": "帝国理工学院图书馆历年试卷库",
            "url": "https://www.imperial.ac.uk/admin-services/library/learning-support/past-exam-papers/",
            "search_template": "https://spiral.imperial.ac.uk/simple-search?query={code}",
            "auth_mode": "sso_or_credentials",
            "note": "Searches Imperial Library past exam papers.",
        },
    },
    {
        "id": "ucl",
        "name": "University College London",
        "short_name": "UCL",
        "zh_name": "伦敦大学学院 (UCL)",
        "region": "United Kingdom",
        "domains": ["ucl.ac.uk"],
        "platforms": [
            {"platform": "moodle", "label": "UCL Moodle", "url": "https://moodle.ucl.ac.uk/"},
        ],
        "past_papers": {
            "supported": True,
            "engine": "dspace_generic",
            "source_name": "UCL Library Exam Papers Online",
            "source_name_zh": "UCL 图书馆历年试卷库",
            "url": "https://exampapers.ucl.ac.uk",
            "auth_mode": "sso_or_credentials",
            "note": "Searches UCL Exam Papers Online by module code & year range.",
        },
    },
    # --- Custom / Other ---
    {
        "id": "custom",
        "name": "Other / Custom University",
        "short_name": "Custom",
        "zh_name": "其他 / 自定义高校",
        "region": "Custom",
        "domains": [],
        "platforms": [
            {"platform": "auto", "label": "Auto-detect", "url": ""},
            {"platform": "canvas", "label": "Canvas", "url": ""},
            {"platform": "blackboard", "label": "Blackboard Learn", "url": ""},
            {"platform": "moodle", "label": "Moodle", "url": ""},
            {"platform": "d2l", "label": "D2L Brightspace", "url": ""},
        ],
        "past_papers": {
            "supported": True,
            "engine": "dspace_generic",
            "source_name": "Custom Exam Repository",
            "source_name_zh": "自定义学校试卷库",
            "url": "",
            "auth_mode": "sso_or_credentials",
            "note": "Optional: enter your university's DSpace or web exam archive URL.",
        },
    },
]

UNIVERSITY_BY_ID: Dict[str, dict] = {u["id"]: u for u in UNIVERSITIES}


def get_university(school_id: str) -> dict:
    """Return university record by id (falls back to 'custom')."""
    sid = (school_id or "").strip().lower()
    return UNIVERSITY_BY_ID.get(sid) or UNIVERSITY_BY_ID["custom"]


def infer_university_from_url(lms_url: str) -> str:
    """Infer school_id from an LMS URL host, or 'custom' if unrecognized."""
    raw = (lms_url or "").strip().lower()
    if not raw:
        return "custom"
    if not raw.startswith(("http://", "https://")):
        raw = "https://" + raw
    host = (urllib.parse.urlparse(raw).hostname or "").lower()
    if not host:
        return "custom"
    for uni in UNIVERSITIES:
        for dom in uni.get("domains") or []:
            if host == dom or host.endswith("." + dom):
                return uni["id"]
    return "custom"


def get_past_papers_meta(school_id: str, custom_exam_url: str = "") -> dict:
    """Return UI-ready metadata describing the active school's Past Papers source."""
    uni = get_university(school_id)
    pp = dict(uni.get("past_papers") or {})
    custom_url = (custom_exam_url or "").strip()
    effective_url = custom_url or (pp.get("url") or "")
    supported = bool(pp.get("supported")) and bool(effective_url)
    host = ""
    if effective_url:
        u = effective_url if effective_url.startswith(("http://", "https://")) else "https://" + effective_url
        host = urllib.parse.urlparse(u).hostname or effective_url
    return {
        "school_id": uni["id"],
        "school_name": uni["name"],
        "school_short": uni["short_name"],
        "school_zh": uni.get("zh_name", uni["name"]),
        "supported": supported,
        "engine": pp.get("engine", "dspace_generic"),
        "source_name": pp.get("source_name") or f"{uni['short_name']} Exam Library",
        "source_name_zh": pp.get("source_name_zh") or pp.get("source_name") or f"{uni['short_name']} 历年试卷库",
        "source_url": effective_url,
        "source_host": host,
        "auth_mode": pp.get("auth_mode", "sso_or_credentials"),
        "note": pp.get("note", ""),
    }


def list_universities_payload() -> List[dict]:
    """Return clean serializable university catalog for the login UI."""
    return [dict(u) for u in UNIVERSITIES]


# ---------------------------------------------------------------------------
# Shared Data Structures & Helpers
# ---------------------------------------------------------------------------

@dataclass
class PastPaperRecord:
    subject_code: str
    subject_title: str
    year_start: int
    year_end: int
    academic_year_raw: str
    term_raw: str
    term_label: str
    session: str
    handle_path: str
    direct_pdf_url: str = ""
    source_name: str = ""


def _norm_course_title_strict(title: str) -> str:
    """Normalize course title for exact matching across minor punctuation/casing differences."""
    s = html_lib.unescape(title or "").lower()
    s = s.replace("&", " and ")
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _format_term_label(term_raw: str) -> str:
    t = (term_raw or "").strip().lower()
    if not t:
        return ""
    if t in ("first", "1", "1st", "sem 1", "semester 1", "term 1", "fall", "autumn", "michaelmas"):
        return "Term 1" if "fall" not in t and "autumn" not in t else t.title()
    if t in ("second", "2", "2nd", "sem 2", "semester 2", "term 2", "spring", "winter", "hilary"):
        return "Term 2" if t not in ("spring", "winter") else t.title()
    if t in ("third", "3", "3rd", "summer", "summer term", "sem 3", "semester 3", "term 3"):
        return "Term 3" if "summer" not in t else "Summer"
    m = re.search(r"(\d+)", t)
    if m:
        return f"Term {int(m.group(1))}"
    return f"Term {term_raw.strip().title()}"


def _parse_year_span(text: str) -> Optional[Tuple[int, int]]:
    """Parse academic year like '2023/2024', '2023-24', '2023/24', or single year '2023'."""
    if not text:
        return None
    m_full = re.search(r"(19\d{2}|20\d{2})\s*[/\-]\s*(19\d{2}|20\d{2})", text)
    if m_full:
        return int(m_full.group(1)), int(m_full.group(2))
    m_short = re.search(r"(19\d{2}|20\d{2})\s*[/\-]\s*(\d{2})(?!\d)", text)
    if m_short:
        y1 = int(m_short.group(1))
        century = (y1 // 100) * 100
        y2 = century + int(m_short.group(2))
        if y2 < y1:
            y2 += 100
        return y1, y2
    m_one = re.search(r"\b(19\d{2}|20\d{2})\b", text)
    if m_one:
        y = int(m_one.group(1))
        return y, y
    return None


def _year_in_range(y1: int, y2: int, year_from: int, year_to: int) -> bool:
    if year_from > year_to:
        year_from, year_to = year_to, year_from
    return (year_from <= y1 <= year_to) or (year_from <= y2 <= year_to)


def _split_dept_num(course_code: str) -> Tuple[str, str]:
    """Split 'CS61A' or 'COMP 2012' into ('CS', '61A') or ('COMP', '2012')."""
    clean = re.sub(r"\s+", "", (course_code or "").strip().upper())
    m = re.match(r"^([A-Z]{2,6})(\d[A-Z0-9]*)$", clean)
    if m:
        return m.group(1), m.group(2)
    return clean, ""


def _resolve_pp_dir(course_dir: Path, created_paths: Optional[List[Path]] = None) -> Path:
    pp_dir = course_dir / "Past Papers"
    if course_dir.exists():
        for entry in course_dir.iterdir():
            if entry.is_dir() and entry.name.lower() == "past papers":
                pp_dir = entry
                break
    if not pp_dir.exists():
        pp_dir.mkdir(parents=True, exist_ok=True)
        if created_paths is not None:
            created_paths.append(pp_dir)
    return pp_dir


# ---------------------------------------------------------------------------
# Base Exam Library Client
# ---------------------------------------------------------------------------

class BaseExamLibraryClient:
    """Common HTTP/auth/download foundation shared by all university exam bank adapters."""

    def __init__(
        self,
        school_id: str,
        source_name: str,
        base_url: str,
        username: str = "",
        password: str = "",
        seed_cookie_jar: Optional[http.cookiejar.CookieJar] = None,
    ):
        self.school_id = school_id
        self.source_name = source_name
        self.base_url = (base_url or "").strip().rstrip("/")
        if self.base_url and not self.base_url.startswith(("http://", "https://")):
            self.base_url = "https://" + self.base_url
        self.username = (username or "").strip()
        self.password = password or ""
        self.cookie_jar = http.cookiejar.CookieJar()
        if seed_cookie_jar is not None:
            try:
                for ck in seed_cookie_jar:
                    self.cookie_jar.set_cookie(ck)
            except Exception:
                pass
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookie_jar)
        )
        self.opener.addheaders = [("User-Agent", USER_AGENT)]

    def _open(self, url: str, data: Optional[bytes] = None, headers: Optional[dict] = None, timeout: int = 30):
        req = urllib.request.Request(url, data=data)
        req.add_header("User-Agent", USER_AGENT)
        if data is not None:
            req.add_header("Content-Type", "application/x-www-form-urlencoded")
        if headers:
            for k, v in headers.items():
                req.add_header(k, v)
        return self.opener.open(req, timeout=timeout)

    def _download_pdf_with_auth_handoff(
        self,
        pdf_url: str,
        dest_path: Path,
        cancel_event: Optional[threading.Event] = None,
    ) -> int:
        """Download a PDF following SAML, Shibboleth, CAS, ADFS, or EZproxy JS redirects."""
        if cancel_event and cancel_event.is_set():
            raise DownloadCancelledError("Download cancelled.")

        resp = self._open(pdf_url, timeout=30)
        cur_url = resp.geturl()
        raw = resp.read()

        for _ in range(10):
            if cancel_event and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled.")

            if raw[:4] == b"%PDF":
                dest_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest_path.with_suffix(dest_path.suffix + ".part")
                try:
                    tmp.write_bytes(raw)
                    if dest_path.exists():
                        dest_path.unlink()
                    tmp.replace(dest_path)
                except Exception:
                    tmp.unlink(missing_ok=True)
                    raise
                return len(raw)

            page = raw.decode("utf-8", "ignore")

            # 1. SAML auto-submit form
            if "SAMLRequest" in page or "SAMLResponse" in page:
                m = re.search(r'<form[^>]*action=["\']([^"\']+)["\'][^>]*>(.*?)</form>', page, re.S | re.I)
                if not m:
                    raise RuntimeError(f"Could not parse SAML form from {self.source_name}.")
                act = urllib.parse.urljoin(cur_url, html_lib.unescape(m.group(1)))
                inputs = {}
                for tag in re.findall(r"<input[^>]+>", m.group(2), re.I):
                    nm = re.search(r'name=["\']([^"\']+)["\']', tag, re.I)
                    vl = re.search(r'value=["\']([^"\']*)["\']', tag, re.I)
                    if nm and not re.search(r'type=["\']submit["\']', tag, re.I):
                        inputs[nm.group(1)] = html_lib.unescape(vl.group(1)) if vl else ""
                resp = self._open(act, data=urllib.parse.urlencode(inputs).encode("utf-8"), timeout=30)
                cur_url = resp.geturl()
                raw = resp.read()
                continue

            # 2. Shibboleth IdP login form (j_username / j_password)
            if "j_username" in page:
                if not self.username or not self.password:
                    raise RuntimeError(f"{self.source_name} requires your university username and password (or browser SSO).")
                m = re.search(r'<form[^>]*action=["\']([^"\']+)["\'][^>]*>(.*?)</form>', page, re.S | re.I)
                if not m:
                    raise RuntimeError(f"Could not locate Shibboleth login form for {self.source_name}.")
                act = urllib.parse.urljoin(cur_url, html_lib.unescape(m.group(1)))
                payload = {
                    "j_username": self.username,
                    "j_password": self.password,
                    "_eventId_proceed": "",
                }
                resp = self._open(act, data=urllib.parse.urlencode(payload).encode("utf-8"), timeout=30)
                cur_url = resp.geturl()
                raw = resp.read()
                err_txt = raw.decode("utf-8", "ignore")
                if "j_username" in err_txt and any(w in err_txt.lower() for w in ("invalid", "incorrect", "failed")):
                    raise RuntimeError(f"{self.source_name} rejected the provided credentials.")
                continue

            # 3. CAS login form (username / password / execution / lt)
            if re.search(r'name=["\']execution["\']', page, re.I) and re.search(r'name=["\']username["\']', page, re.I):
                if not self.username or not self.password:
                    raise RuntimeError(f"{self.source_name} requires university CAS login.")
                m = re.search(r'<form[^>]*action=["\']([^"\']+)["\'][^>]*>(.*?)</form>', page, re.S | re.I)
                if m:
                    act = urllib.parse.urljoin(cur_url, html_lib.unescape(m.group(1)))
                    inputs = {}
                    for tag in re.findall(r"<input[^>]+>", m.group(2), re.I):
                        nm = re.search(r'name=["\']([^"\']+)["\']', tag, re.I)
                        vl = re.search(r'value=["\']([^"\']*)["\']', tag, re.I)
                        if nm:
                            inputs[nm.group(1)] = html_lib.unescape(vl.group(1)) if vl else ""
                    inputs["username"] = self.username
                    inputs["password"] = self.password
                    resp = self._open(act, data=urllib.parse.urlencode(inputs).encode("utf-8"), timeout=30)
                    cur_url = resp.geturl()
                    raw = resp.read()
                    continue

            # 4. ADFS login form
            if 'id="loginForm"' in page or 'name="UserName"' in page:
                m = re.search(r'<form[^>]*action=["\']([^"\']+)["\'][^>]*>', page, re.I)
                if not m:
                    raise RuntimeError(f"Could not locate ADFS login form for {self.source_name}.")
                act = urllib.parse.urljoin(cur_url, html_lib.unescape(m.group(1)))
                u = self.username
                if "adfs.polyu.edu.hk" in cur_url.lower() and not re.search(r"[@\\]", u):
                    u = f"hh\\{u}"
                payload = {
                    "UserName": u,
                    "Password": self.password,
                    "AuthMethod": "FormsAuthentication",
                    "Kmsi": "true",
                }
                resp = self._open(act, data=urllib.parse.urlencode(payload).encode("utf-8"), timeout=30)
                cur_url = resp.geturl()
                raw = resp.read()
                continue

            # 5. EZproxy JS handoff
            m_loc = re.search(r"location\.href\s*=\s*['\"]([^'\"]+)['\"]", page)
            if m_loc:
                nxt = urllib.parse.urljoin(cur_url, html_lib.unescape(m_loc.group(1)))
                resp = self._open(nxt, headers={"Referer": cur_url}, timeout=60)
                cur_url = resp.geturl()
                chunks = []
                while True:
                    if cancel_event and cancel_event.is_set():
                        try:
                            resp.close()
                        except Exception:
                            pass
                        raise DownloadCancelledError("Download cancelled.")
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    chunks.append(chunk)
                raw = b"".join(chunks)
                continue

            raise RuntimeError(
                f"{self.source_name} returned a non-PDF page at {cur_url} (institutional SSO/2FA or campus VPN may be required)."
            )

        raise RuntimeError(f"Too many redirects while downloading past paper from {self.source_name}.")

    def search_papers(
        self,
        course_code: str,
        course_name: str,
        year_from: int,
        year_to: int,
        log: Callable[[str], None] = lambda _: None,
        cancel_event: Optional[threading.Event] = None,
    ) -> List[PastPaperRecord]:
        raise NotImplementedError

    def _get_item_pdf_links(self, record: PastPaperRecord) -> List[str]:
        if record.direct_pdf_url:
            return [record.direct_pdf_url]
        return []

    def _format_paper_stem(self, paper: PastPaperRecord) -> str:
        yr_str = f"{paper.year_start}-{paper.year_end}" if paper.year_start != paper.year_end else str(paper.year_start)
        parts = [paper.subject_code]
        if paper.subject_title:
            parts.append(paper.subject_title)
        parts.append(yr_str)
        if paper.term_label:
            parts.append(paper.term_label)
        sess_low = (paper.session or "").strip().lower()
        if sess_low and sess_low != "examination":
            parts.append(f"{paper.session.strip()} Exam Paper")
        else:
            parts.append("Exam Paper")
        return sanitize_filename(" ".join(parts))

    def download_course_past_papers(
        self,
        course: CourseInfo,
        course_dir: Path,
        year_from: int,
        year_to: int,
        log: Callable[[str], None] = lambda _: None,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
        created_paths: Optional[List[Path]] = None,
    ) -> dict:
        stats = {"downloaded": 0, "skipped": 0, "failed": 0, "found": 0, "source": self.source_name}
        try:
            papers = self.search_papers(
                course_code=course.short_code,
                course_name=course.name,
                year_from=year_from,
                year_to=year_to,
                log=log,
                cancel_event=cancel_event,
            )
        except DownloadCancelledError:
            raise
        except Exception as exc:
            log(f"  [Past Papers] Could not query {self.source_name} ({self.base_url}): {exc}")
            stats["failed"] += 1
            return stats

        stats["found"] = len(papers)
        if not papers:
            log(
                f"  [Past Papers] No matching past papers found on {self.source_name} for {course.short_code} ({year_from}-{year_to})."
            )
            return stats

        log(f"  [Past Papers] Found {len(papers)} matching paper(s) on {self.source_name}.")
        pp_dir = _resolve_pp_dir(course_dir, created_paths=created_paths)
        total = len(papers)
        used_names: Set[str] = set()

        for idx, paper in enumerate(papers, 1):
            if cancel_event and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled.")

            base_stem = self._format_paper_stem(paper)
            yr_str = f"{paper.year_start}-{paper.year_end}" if paper.year_start != paper.year_end else str(paper.year_start)

            if progress_cb:
                progress_cb(idx - 1, total, f"{course.short_code} Past Paper ({self.school_id.upper()}): {yr_str} {paper.term_label}")

            try:
                pdf_links = self._get_item_pdf_links(paper)
                if not pdf_links:
                    log(f"  [Past Papers] No PDF attached for {base_stem}, skipping.")
                    continue

                for f_idx, pdf_url in enumerate(pdf_links, 1):
                    if cancel_event and cancel_event.is_set():
                        raise DownloadCancelledError("Download cancelled.")

                    stem_candidate = (
                        base_stem
                        if (len(pdf_links) == 1 and base_stem.lower() not in used_names)
                        else f"{base_stem} ({f_idx})"
                    )
                    suffix_n = f_idx
                    while stem_candidate.lower() in used_names:
                        suffix_n += 1
                        stem_candidate = f"{base_stem} ({suffix_n})"
                    used_names.add(stem_candidate.lower())

                    dest = pp_dir / f"{stem_candidate}.pdf"
                    if dest.exists() and dest.stat().st_size > 100:
                        log(f"  [Skip] Past Papers/{dest.name} already exists")
                        stats["skipped"] += 1
                        continue

                    self._download_pdf_with_auth_handoff(pdf_url, dest, cancel_event=cancel_event)
                    if created_paths is not None:
                        created_paths.append(dest)
                    log(f"  [Past Papers] Saved Past Papers/{dest.name}")
                    stats["downloaded"] += 1

            except DownloadCancelledError:
                raise
            except Exception as exc:
                stats["failed"] += 1
                log(f"  [Error] Past paper {base_stem}: {exc}")

            if progress_cb:
                progress_cb(idx, total, f"{course.short_code} Past Papers: {idx}/{total}")

        return stats


# ---------------------------------------------------------------------------
# 1. PolyU Library Exam Papers Client (Verified Live)
# ---------------------------------------------------------------------------

class PolyUExamLibraryClient(BaseExamLibraryClient):
    """Searches and downloads past exam papers from PolyU Library (exam.lib.polyu.edu.hk) via EZproxy/Shibboleth."""

    BASE_URL = "https://exam.lib.polyu.edu.hk"

    def __init__(
        self,
        username: str,
        password: str,
        seed_cookie_jar: Optional[http.cookiejar.CookieJar] = None,
    ):
        super().__init__(
            school_id="polyu",
            source_name="PolyU Library Examination Paper Database",
            base_url=self.BASE_URL,
            username=username,
            password=password,
            seed_cookie_jar=seed_cookie_jar,
        )

    def search_papers(
        self,
        course_code: str,
        course_name: str,
        year_from: int,
        year_to: int,
        log: Callable[[str], None] = lambda _: None,
        cancel_event: Optional[threading.Event] = None,
    ) -> List[PastPaperRecord]:
        if year_from > year_to:
            year_from, year_to = year_to, year_from

        target_code = (course_code or "").strip().upper()
        raw_name = (course_name or "").strip()
        if raw_name.upper().startswith(target_code + " "):
            raw_name = raw_name[len(target_code) :].strip()
        target_name_norm = _norm_course_title_strict(raw_name)

        log(
            f"  Searching {self.source_name} for {target_code} ({raw_name}) past papers ({year_from}-{year_to}) ..."
        )

        matched: List[PastPaperRecord] = []
        seen_handles: Set[str] = set()
        start = 0
        rpp = 100

        for _page_num in range(10):
            if cancel_event and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled.")

            search_url = (
                f"{self.base_url}/simple-search?"
                + urllib.parse.urlencode(
                    {
                        "query": "",
                        "filter_field_1": "subjectcode",
                        "filter_type_1": "equals",
                        "filter_value_1": target_code,
                        "rpp": str(rpp),
                        "start": str(start),
                    }
                )
            )
            page = self._open(search_url, timeout=25).read().decode("utf-8", "ignore")
            rows = re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S | re.I)

            page_handles = 0
            for r in rows:
                link_m = re.search(r'href=["\'](/handle/[^"\']+)["\']', r, re.I)
                if not link_m:
                    continue
                handle = html_lib.unescape(link_m.group(1)).strip()
                if handle in seen_handles:
                    continue
                cells = [
                    re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html_lib.unescape(c))).strip()
                    for c in re.findall(r"<td[^>]*>(.*?)</td>", r, re.S | re.I)
                ]
                if len(cells) < 4:
                    continue
                page_handles += 1
                seen_handles.add(handle)

                row_code = cells[0].strip().upper()
                row_title = cells[1].strip()
                row_year = cells[2].strip()
                row_term = cells[3].strip()
                row_session = cells[4].strip() if len(cells) > 4 else "Examination"

                if row_code != target_code:
                    continue
                if target_name_norm and _norm_course_title_strict(row_title) != target_name_norm:
                    continue
                span = _parse_year_span(row_year)
                if not span:
                    continue
                y1, y2 = span
                if not _year_in_range(y1, y2, year_from, year_to):
                    continue

                matched.append(
                    PastPaperRecord(
                        subject_code=row_code,
                        subject_title=row_title,
                        year_start=y1,
                        year_end=y2,
                        academic_year_raw=row_year,
                        term_raw=row_term,
                        term_label=_format_term_label(row_term),
                        session=row_session,
                        handle_path=handle,
                        source_name=self.source_name,
                    )
                )

            if page_handles < rpp:
                break
            start += rpp

        matched.sort(key=lambda p: (p.year_start, p.year_end, p.term_label, p.session))
        return matched

    def _get_item_pdf_links(self, record: PastPaperRecord) -> List[str]:
        item_url = urllib.parse.urljoin(self.base_url + "/", record.handle_path.lstrip("/"))
        page = self._open(item_url, timeout=25).read().decode("utf-8", "ignore")
        links = []
        seen: Set[str] = set()
        for raw_href in re.findall(r'href=["\']([^"\']*bitstream[^"\']*\.pdf[^"\']*)["\']', page, re.I):
            href = urllib.parse.urljoin(item_url, html_lib.unescape(raw_href).strip())
            if href not in seen:
                seen.add(href)
                links.append(href)
        return links


# ---------------------------------------------------------------------------
# 2. Generic DSpace Exam Library Client (DSpace Classic + DSpace 7/8 REST)
# ---------------------------------------------------------------------------

class DSpaceExamLibraryClient(BaseExamLibraryClient):
    """
    Universal DSpace Exam Papers adapter supporting:
      - DSpace Classic / JSPUI / XMLUI (`/simple-search?query=CODE` & `/discover?query=CODE`)
      - DSpace 7/8 Angular + REST API (`/server/api/discover/search/objects?query=CODE`)
    Works for CUHK, CityU, HKBU, UofT TSpace, NTU DR-NTU, UCL, and custom DSpace URLs.
    """

    def _search_dspace7_api(
        self, target_code: str, raw_name: str, year_from: int, year_to: int, cancel_event: Optional[threading.Event]
    ) -> List[PastPaperRecord]:
        api_url = (
            f"{self.base_url}/server/api/discover/search/objects?"
            + urllib.parse.urlencode({"query": target_code, "dsoType": "ITEM", "size": "100"})
        )
        try:
            resp = self._open(api_url, headers={"Accept": "application/json"}, timeout=20)
            data = json.loads(resp.read().decode("utf-8", "ignore"))
        except Exception:
            return []

        objects = (
            data.get("_embedded", {})
            .get("searchResult", {})
            .get("_embedded", {})
            .get("objects", [])
        )
        if not objects:
            return []

        code_re = re.compile(rf"\b{re.escape(target_code)}\b", re.I)
        dept, num = _split_dept_num(target_code)
        spaced_re = re.compile(rf"\b{re.escape(dept)}\s*{re.escape(num)}\b", re.I) if dept and num else code_re
        results: List[PastPaperRecord] = []

        for obj in objects:
            if cancel_event and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled.")
            item = obj.get("_embedded", {}).get("indexableObject") or {}
            md = item.get("metadata") or {}
            title = (md.get("dc.title") or [{}])[0].get("value") or item.get("name") or ""
            date_val = (
                (md.get("dc.date.issued") or [{}])[0].get("value")
                or (md.get("dc.date") or [{}])[0].get("value")
                or title
            )
            combined = f"{title} {date_val}"
            if not (code_re.search(combined) or spaced_re.search(combined)):
                continue
            span = _parse_year_span(date_val) or _parse_year_span(title)
            if not span or not _year_in_range(span[0], span[1], year_from, year_to):
                continue

            item_uuid = item.get("uuid") or item.get("id") or ""
            handle = item.get("handle") or ""
            term_m = re.search(r"\b(Term\s*\d|Sem(?:ester)?\s*\d|Fall|Spring|Winter|Summer)\b", title, re.I)
            results.append(
                PastPaperRecord(
                    subject_code=target_code,
                    subject_title=raw_name or title[:60],
                    year_start=span[0],
                    year_end=span[1],
                    academic_year_raw=date_val,
                    term_raw=term_m.group(1) if term_m else "",
                    term_label=_format_term_label(term_m.group(1)) if term_m else "",
                    session="Examination",
                    handle_path=f"/handle/{handle}" if handle else f"/items/{item_uuid}",
                    direct_pdf_url=f"{self.base_url}/server/api/core/items/{item_uuid}/bundles" if item_uuid else "",
                    source_name=self.source_name,
                )
            )
        return results

    def search_papers(
        self,
        course_code: str,
        course_name: str,
        year_from: int,
        year_to: int,
        log: Callable[[str], None] = lambda _: None,
        cancel_event: Optional[threading.Event] = None,
    ) -> List[PastPaperRecord]:
        if not self.base_url:
            raise RuntimeError("No exam repository URL configured for this university.")
        if year_from > year_to:
            year_from, year_to = year_to, year_from

        target_code = re.sub(r"\s+", "", (course_code or "").strip().upper())
        raw_name = (course_name or "").strip()
        if raw_name.upper().startswith(target_code + " "):
            raw_name = raw_name[len(target_code) :].strip()
        dept, num = _split_dept_num(target_code)
        code_re = re.compile(rf"\b{re.escape(dept)}\s*[-_]?\s*{re.escape(num)}\b", re.I) if dept and num else re.compile(re.escape(target_code), re.I)

        log(f"  Searching {self.source_name} for {target_code} ({year_from}-{year_to}) ...")

        # Try modern DSpace 7/8 REST API first
        api_hits = self._search_dspace7_api(target_code, raw_name, year_from, year_to, cancel_event)
        if api_hits:
            api_hits.sort(key=lambda p: (p.year_start, p.year_end, p.term_label))
            return api_hits

        # Fallback to DSpace Classic HTML (/simple-search and /discover)
        matched: List[PastPaperRecord] = []
        seen: Set[str] = set()
        candidate_urls = [
            f"{self.base_url}/simple-search?" + urllib.parse.urlencode({"query": target_code, "rpp": "100"}),
            f"{self.base_url}/discover?" + urllib.parse.urlencode({"query": target_code, "rpp": "100"}),
        ]

        for surl in candidate_urls:
            if cancel_event and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled.")
            try:
                page = self._open(surl, timeout=25).read().decode("utf-8", "ignore")
            except Exception:
                continue

            # Parse both table rows (JSPUI) and artifact list blocks (XMLUI)
            blocks = re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S | re.I)
            blocks += re.findall(r'<div[^>]*class=["\'][^"\']*artifact-description[^"\']*["\'][^>]*>(.*?)</div>', page, re.S | re.I)

            for blk in blocks:
                link_m = re.search(r'href=["\']([^"\']*/handle/[^"\']+)["\']', blk, re.I)
                if not link_m:
                    continue
                handle = html_lib.unescape(link_m.group(1)).strip()
                if handle in seen:
                    continue
                plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html_lib.unescape(blk))).strip()
                if not code_re.search(plain):
                    continue
                span = _parse_year_span(plain)
                if not span or not _year_in_range(span[0], span[1], year_from, year_to):
                    continue
                seen.add(handle)
                term_m = re.search(r"\b(Term\s*\d|Sem(?:ester)?\s*\d|Fall|Spring|Winter|Summer)\b", plain, re.I)
                matched.append(
                    PastPaperRecord(
                        subject_code=target_code,
                        subject_title=raw_name,
                        year_start=span[0],
                        year_end=span[1],
                        academic_year_raw=f"{span[0]}-{span[1]}",
                        term_raw=term_m.group(1) if term_m else "",
                        term_label=_format_term_label(term_m.group(1)) if term_m else "",
                        session="Examination",
                        handle_path=handle,
                        source_name=self.source_name,
                    )
                )
            if matched:
                break

        matched.sort(key=lambda p: (p.year_start, p.year_end, p.term_label))
        return matched

    def _get_item_pdf_links(self, record: PastPaperRecord) -> List[str]:
        # DSpace 7/8 REST bundles endpoint
        if record.direct_pdf_url and "/server/api/core/items/" in record.direct_pdf_url:
            try:
                bdata = json.loads(self._open(record.direct_pdf_url, headers={"Accept": "application/json"}, timeout=20).read().decode("utf-8", "ignore"))
                links: List[str] = []
                for b in bdata.get("_embedded", {}).get("bundles", []):
                    if (b.get("name") or "").upper() != "ORIGINAL":
                        continue
                    bs_href = (b.get("_links", {}).get("bitstreams") or {}).get("href")
                    if not bs_href:
                        continue
                    bs_data = json.loads(self._open(bs_href, headers={"Accept": "application/json"}, timeout=20).read().decode("utf-8", "ignore"))
                    for bs in bs_data.get("_embedded", {}).get("bitstreams", []):
                        fname = (bs.get("name") or "").lower()
                        content_href = (bs.get("_links", {}).get("content") or {}).get("href")
                        if content_href and (fname.endswith(".pdf") or not fname):
                            links.append(content_href)
                if links:
                    return links
            except Exception:
                pass

        item_url = urllib.parse.urljoin(self.base_url + "/", record.handle_path.lstrip("/"))
        page = self._open(item_url, timeout=25).read().decode("utf-8", "ignore")
        links = []
        seen: Set[str] = set()
        for raw_href in re.findall(r'href=["\']([^"\']*(?:bitstream|download)[^"\']*\.pdf[^"\']*)["\']', page, re.I):
            href = urllib.parse.urljoin(item_url, html_lib.unescape(raw_href).strip())
            if href not in seen:
                seen.add(href)
                links.append(href)
        return links


# ---------------------------------------------------------------------------
# 3. UC Berkeley HKN Public Exam Archive Client
# ---------------------------------------------------------------------------

class BerkeleyHKNExamClient(BaseExamLibraryClient):
    """Downloads public CS/EE/EECS past exams directly from UC Berkeley HKN (hkn.eecs.berkeley.edu)."""

    def __init__(self, username: str = "", password: str = "", seed_cookie_jar=None):
        super().__init__(
            school_id="berkeley",
            source_name="UC Berkeley HKN Exam Archive",
            base_url="https://hkn.eecs.berkeley.edu",
            username=username,
            password=password,
            seed_cookie_jar=seed_cookie_jar,
        )

    def search_papers(
        self,
        course_code: str,
        course_name: str,
        year_from: int,
        year_to: int,
        log: Callable[[str], None] = lambda _: None,
        cancel_event: Optional[threading.Event] = None,
    ) -> List[PastPaperRecord]:
        dept, num = _split_dept_num(course_code)
        if not dept or not num:
            return []
        url = f"{self.base_url}/exams/course/{dept.lower()}/{num.lower()}"
        log(f"  Searching {self.source_name} ({url}) for {dept}{num} ({year_from}-{year_to}) ...")
        page = self._open(url, timeout=25).read().decode("utf-8", "ignore")
        rows = re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S | re.I)
        results: List[PastPaperRecord] = []
        seen_urls: Set[str] = set()
        for row in rows:
            if cancel_event and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled.")
            plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html_lib.unescape(row))).strip()
            span = _parse_year_span(plain)
            if not span or not _year_in_range(span[0], span[1], year_from, year_to):
                continue
            term_m = re.search(r"\b(Fall|Spring|Summer)\b", plain, re.I)
            term_lbl = term_m.group(1).title() if term_m else ""
            for m in re.finditer(r'<a[^>]*href=["\']([^"\']+\.pdf[^"\']*)["\'][^>]*>(.*?)</a>', row, re.S | re.I):
                pdf_url = urllib.parse.urljoin(url, html_lib.unescape(m.group(1)).strip())
                if pdf_url in seen_urls:
                    continue
                seen_urls.add(pdf_url)
                lbl = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html_lib.unescape(m.group(2)))).strip() or "Exam"
                results.append(
                    PastPaperRecord(
                        subject_code=f"{dept}{num}",
                        subject_title=course_name or "",
                        year_start=span[0],
                        year_end=span[1],
                        academic_year_raw=str(span[0]),
                        term_raw=term_lbl,
                        term_label=term_lbl,
                        session=lbl,
                        handle_path=pdf_url,
                        direct_pdf_url=pdf_url,
                        source_name=self.source_name,
                    )
                )
        results.sort(key=lambda p: (p.year_start, p.term_label, p.session))
        return results


# ---------------------------------------------------------------------------
# 4. MIT OpenCourseWare Public Exam Archive Client
# ---------------------------------------------------------------------------

class MITOCWExamClient(BaseExamLibraryClient):
    """Searches public MIT OpenCourseWare courses for past midterms, finals & solutions."""

    def __init__(self, username: str = "", password: str = "", seed_cookie_jar=None):
        super().__init__(
            school_id="mit",
            source_name="MIT OpenCourseWare Exam Archive",
            base_url="https://ocw.mit.edu",
            username=username,
            password=password,
            seed_cookie_jar=seed_cookie_jar,
        )

    def search_papers(
        self,
        course_code: str,
        course_name: str,
        year_from: int,
        year_to: int,
        log: Callable[[str], None] = lambda _: None,
        cancel_event: Optional[threading.Event] = None,
    ) -> List[PastPaperRecord]:
        code_clean = (course_code or "").strip().upper()
        log(f"  Searching {self.source_name} for {code_clean} ({year_from}-{year_to}) ...")
        api_url = (
            "https://open.mit.edu/api/v0/search/?"
            + urllib.parse.urlencode({"q": code_clean, "type": "course", "offered_by": "OCW"})
        )
        try:
            data = json.loads(self._open(api_url, timeout=20).read().decode("utf-8", "ignore"))
        except Exception:
            return []

        results: List[PastPaperRecord] = []
        seen_urls: Set[str] = set()
        for hit in (data.get("hits", {}).get("hits") or [])[:5]:
            if cancel_event and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled.")
            src = hit.get("_source") or {}
            c_url = (src.get("url") or "").rstrip("/")
            if not c_url:
                continue
            runs = src.get("runs") or []
            yr = None
            sem = ""
            if runs:
                yr = runs[0].get("year")
                sem = runs[0].get("semester") or ""
            yr_int = int(yr) if yr and str(yr).isdigit() else year_to
            if not _year_in_range(yr_int, yr_int, year_from, year_to):
                continue

            for sub in ("pages/exams/", "pages/quizzes/"):
                page_url = f"{c_url}/{sub}"
                try:
                    html_txt = self._open(page_url, timeout=15).read().decode("utf-8", "ignore")
                except Exception:
                    continue
                for m in re.finditer(r'<a[^>]*href=["\']([^"\']+\.pdf[^"\']*)["\'][^>]*>(.*?)</a>', html_txt, re.S | re.I):
                    pdf_url = urllib.parse.urljoin(page_url, html_lib.unescape(m.group(1)).strip())
                    if pdf_url in seen_urls:
                        continue
                    seen_urls.add(pdf_url)
                    lbl = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html_lib.unescape(m.group(2)))).strip() or "Exam"
                    results.append(
                        PastPaperRecord(
                            subject_code=code_clean,
                            subject_title=course_name or (src.get("title") or ""),
                            year_start=yr_int,
                            year_end=yr_int,
                            academic_year_raw=str(yr_int),
                            term_raw=sem,
                            term_label=sem.title() if sem else "",
                            session=lbl[:50],
                            handle_path=pdf_url,
                            direct_pdf_url=pdf_url,
                            source_name=self.source_name,
                        )
                    )
        return results


# ---------------------------------------------------------------------------
# 5. Generic Web Exam Bank Client (HKU, Princeton, NUS, Waterloo, UniMelb, etc.)
# ---------------------------------------------------------------------------

class WebExamBankClient(BaseExamLibraryClient):
    """Searches university web exam portals for matching course exam PDFs."""

    def __init__(
        self,
        school_id: str,
        source_name: str,
        base_url: str,
        search_template: str = "",
        username: str = "",
        password: str = "",
        seed_cookie_jar=None,
    ):
        super().__init__(
            school_id=school_id,
            source_name=source_name,
            base_url=base_url,
            username=username,
            password=password,
            seed_cookie_jar=seed_cookie_jar,
        )
        self.search_template = search_template or base_url

    def search_papers(
        self,
        course_code: str,
        course_name: str,
        year_from: int,
        year_to: int,
        log: Callable[[str], None] = lambda _: None,
        cancel_event: Optional[threading.Event] = None,
    ) -> List[PastPaperRecord]:
        target_code = re.sub(r"\s+", "", (course_code or "").strip().upper())
        dept, num = _split_dept_num(target_code)
        code_re = re.compile(rf"\b{re.escape(dept)}\s*[-_]?\s*{re.escape(num)}\b", re.I) if dept and num else re.compile(re.escape(target_code), re.I)
        search_url = self.search_template.format(code=urllib.parse.quote(target_code))
        log(f"  Searching {self.source_name} ({search_url}) for {target_code} ({year_from}-{year_to}) ...")

        resp = self._open(search_url, timeout=25)
        cur_url = resp.geturl()
        page = resp.read().decode("utf-8", "ignore")

        results: List[PastPaperRecord] = []
        seen_urls: Set[str] = set()
        for m in re.finditer(r'<a[^>]*href=["\']([^"\']+\.pdf[^"\']*)["\'][^>]*>(.*?)</a>', page, re.S | re.I):
            if cancel_event and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled.")
            href = urllib.parse.urljoin(cur_url, html_lib.unescape(m.group(1)).strip())
            if href in seen_urls:
                continue
            lbl = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html_lib.unescape(m.group(2)))).strip()
            ctx = f"{lbl} {urllib.parse.unquote(href)}"
            if not code_re.search(ctx):
                continue
            span = _parse_year_span(ctx)
            if span and not _year_in_range(span[0], span[1], year_from, year_to):
                continue
            y1, y2 = span if span else (year_to, year_to)
            seen_urls.add(href)
            term_m = re.search(r"\b(Term\s*\d|Sem(?:ester)?\s*\d|Fall|Spring|Winter|Summer)\b", ctx, re.I)
            results.append(
                PastPaperRecord(
                    subject_code=target_code,
                    subject_title=course_name or "",
                    year_start=y1,
                    year_end=y2,
                    academic_year_raw=f"{y1}-{y2}" if y1 != y2 else str(y1),
                    term_raw=term_m.group(1) if term_m else "",
                    term_label=_format_term_label(term_m.group(1)) if term_m else "",
                    session=lbl[:40] or "Examination",
                    handle_path=href,
                    direct_pdf_url=href,
                    source_name=self.source_name,
                )
            )
        results.sort(key=lambda p: (p.year_start, p.year_end, p.term_label))
        return results


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def create_exam_library_client(
    school_id: str,
    username: str = "",
    password: str = "",
    custom_exam_url: str = "",
    seed_cookie_jar: Optional[http.cookiejar.CookieJar] = None,
) -> Optional[BaseExamLibraryClient]:
    """Instantiate the matching university Past Papers client for `school_id`."""
    uni = get_university(school_id)
    pp = uni.get("past_papers") or {}
    engine = pp.get("engine", "dspace_generic")
    effective_url = (custom_exam_url or "").strip() or (pp.get("url") or "")
    source_name = pp.get("source_name") or f"{uni['short_name']} Exam Library"

    if not effective_url and engine not in ("polyu_dspace", "berkeley_hkn", "mit_ocw"):
        return None

    if engine == "polyu_dspace" and not custom_exam_url:
        return PolyUExamLibraryClient(username=username, password=password, seed_cookie_jar=seed_cookie_jar)
    if engine == "berkeley_hkn" and not custom_exam_url:
        return BerkeleyHKNExamClient(username=username, password=password, seed_cookie_jar=seed_cookie_jar)
    if engine == "mit_ocw" and not custom_exam_url:
        return MITOCWExamClient(username=username, password=password, seed_cookie_jar=seed_cookie_jar)
    if engine == "web_exam_bank":
        return WebExamBankClient(
            school_id=uni["id"],
            source_name=source_name,
            base_url=effective_url,
            search_template=pp.get("search_template") or effective_url,
            username=username,
            password=password,
            seed_cookie_jar=seed_cookie_jar,
        )
    return DSpaceExamLibraryClient(
        school_id=uni["id"],
        source_name=source_name if not custom_exam_url else f"{uni['short_name']} Custom Exam Repository",
        base_url=effective_url,
        username=username,
        password=password,
        seed_cookie_jar=seed_cookie_jar,
    )
