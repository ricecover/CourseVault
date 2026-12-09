#!/usr/bin/env python3
"""
Multi-LMS Client Module (Zero External Dependencies)
----------------------------------------------------
Supports four major university LMS platforms under one unified interface:
  - Canvas LMS       (e.g., canvas.polyu.edu.hk, *.instructure.com)
  - Blackboard Learn (Ultra & Original, e.g., learn.polyu.edu.hk, *.blackboard.com)
  - Moodle           (3.x / 4.x / 5.x, e.g., moodle.hku.hk, *.moodlecloud.com)
  - D2L Brightspace  (Valence LP/LE APIs, e.g., *.brightspace.com, learn.uwaterloo.ca)

Also includes a pure-Python Edge/Chrome CDP browser sign-in helper for universities
that require Microsoft Entra ID, Duo 2FA, Okta, or custom SSO flows.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime
import hashlib
import html as html_lib
import http.cookiejar
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import struct
import subprocess
import tempfile
import threading
import time
from typing import Callable, Dict, List, Optional, Set, Tuple
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

SUPPORTED_PLATFORMS = {
    "auto": "Auto-detect",
    "canvas": "Canvas",
    "blackboard": "Blackboard",
    "moodle": "Moodle",
    "d2l": "D2L Brightspace",
}


class DownloadCancelledError(Exception):
    """Raised when the user cancels an active scan or download."""


def html_to_markdown(raw_html: str) -> str:
    """Convert LMS HTML (syllabus, announcements, assignment instructions) into clean Markdown."""
    if not raw_html or not raw_html.strip():
        return ""
    text = raw_html
    # Strip script/style blocks completely
    text = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", "", text, flags=re.S | re.IGNORECASE)
    # Preserve code blocks first
    text = re.sub(
        r"<pre\b[^>]*>\s*<code\b[^>]*>(.*?)</code>\s*</pre>",
        lambda m: f"\n```\n{html_lib.unescape(re.sub(r'<[^>]+>', '', m.group(1))).strip()}\n```\n",
        text,
        flags=re.S | re.IGNORECASE,
    )
    text = re.sub(
        r"<code\b[^>]*>(.*?)</code>",
        lambda m: f"`{html_lib.unescape(re.sub(r'<[^>]+>', '', m.group(1))).strip()}`",
        text,
        flags=re.S | re.IGNORECASE,
    )
    # Headings
    for lvl in range(1, 5):
        hashes = "#" * lvl
        text = re.sub(
            rf"<h{lvl}\b[^>]*>(.*?)</h{lvl}>",
            lambda m, h=hashes: f"\n\n{h} {re.sub(r'<[^>]+>', '', m.group(1)).strip()}\n\n",
            text,
            flags=re.S | re.IGNORECASE,
        )
    # Links (skip bare empty anchors)
    def _rep_link(m):
        href = html_lib.unescape(m.group(1) or "").strip()
        lbl = re.sub(r"<[^>]+>", "", m.group(2) or "").strip()
        if not lbl:
            return href
        if not href or href.startswith("javascript:"):
            return lbl
        return f"[{lbl}]({href})"
    text = re.sub(r'<a\b[^>]*href=["\']([^"\']*)["\'][^>]*>(.*?)</a>', _rep_link, text, flags=re.S | re.IGNORECASE)
    # Bold / Italic
    text = re.sub(r"<(strong|b)\b[^>]*>(.*?)</\1>", lambda m: f"**{m.group(2).strip()}**" if m.group(2).strip() else "", text, flags=re.S | re.IGNORECASE)
    text = re.sub(r"<(em|i)\b[^>]*>(.*?)</\1>", lambda m: f"*{m.group(2).strip()}*" if m.group(2).strip() else "", text, flags=re.S | re.IGNORECASE)
    # List items & horizontal rules
    text = re.sub(r"<li\b[^>]*>", "\n- ", text, flags=re.IGNORECASE)
    text = re.sub(r"</li>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<hr\b[^>]*/?>", "\n\n---\n\n", text, flags=re.IGNORECASE)
    # Table cells / rows
    text = re.sub(r"</t[dh]>\s*<t[dh]\b[^>]*>", " | ", text, flags=re.IGNORECASE)
    text = re.sub(r"</tr>", "\n", text, flags=re.IGNORECASE)
    # Line breaks & paragraph tags
    text = re.sub(r"<br\b[^>]*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</(p|div|section|article|blockquote|ul|ol|table)>", "\n\n", text, flags=re.IGNORECASE)
    # Strip remaining HTML tags
    text = re.sub(r"<[^>]+>", "", text)
    text = html_lib.unescape(text)
    # Normalize whitespace & excessive blank lines
    lines = [re.sub(r"[ \t]+", " ", ln).rstrip() for ln in text.splitlines()]
    out = "\n".join(lines)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


def sanitize_filename(name: str, replacement: str = "_", allow_leading_dot: bool = False) -> str:
    name = html_lib.unescape(name or "").strip()
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', replacement, name)
    name = re.sub(r"\s+", " ", name)
    if allow_leading_dot:
        name = name.rstrip(" .").lstrip(" ")
        if name in ("", ".", ".."):
            return "unnamed"
    else:
        name = name.strip(" .")
    return name or "unnamed"


def extract_course_code(raw_code: str, name: str = "") -> str:
    """Extract clean subject code like COMP2021, CS101, MATH2411, or CBS1CM29."""
    for candidate in (raw_code or "", name or ""):
        m = re.match(r"^\s*([A-Za-z]{2,6}\s*\d[A-Za-z0-9]{1,6})(?:[_\-\s:,/]|$)", candidate)
        if m:
            return re.sub(r"\s+", "", m.group(1)).upper()
    if raw_code:
        token = re.split(r"[_\s:/]+", raw_code.strip())[0]
        if token:
            return token.upper()
    return sanitize_filename(name)[:16] or "COURSE"


def format_course_display_name(raw_code: str, raw_name: str) -> str:
    code = extract_course_code(raw_code, raw_name)
    name = html_lib.unescape(raw_name or "").strip()
    # Strip redundant leading code separators like "COMP2021: ..." or "COMP2021 - ..."
    m_strip = re.match(rf"^{re.escape(code)}\s*[-:–—_/]?\s*(.*)$", name, re.IGNORECASE)
    if m_strip and m_strip.group(1).strip():
        name = m_strip.group(1).strip()
    elif name.upper().startswith(code.upper()):
        return name
    # Convert ALL CAPS names to readable Title Case while keeping short acronyms
    if name.isupper() and len(name) > 4:
        words = []
        for w in name.split():
            if "-" in w:
                words.append("-".join(p.capitalize() for p in w.split("-")))
            elif w.lower() in {"and", "of", "in", "for", "to", "the", "on", "with", "by"} and words:
                words.append(w.lower())
            else:
                words.append(w.capitalize())
        name = " ".join(words)
    return f"{code} {name}".strip() if name else code


def infer_intake_year(username: str, fallback: int = 2025) -> int:
    m = re.match(r"^\s*(\d{2})\d{5,}", username or "")
    if m:
        yr = 2000 + int(m.group(1))
        if 2015 <= yr <= 2040:
            return yr
    return fallback


def parse_semester_label(
    term_name: str,
    course_code: str,
    intake_year: int,
    start_date_hint: Optional[str] = None,
) -> Tuple[Tuple[int, int], str, str]:
    """
    Map any LMS term / course_code / start_date into (sort_key, layer_code, detail_label).
    Example: '1st Sem. (2026/27)' with intake_year=2025 -> ((2, 1), 'Y2S1', '1st Sem. (2026/27)')
    """
    term_text = (term_name or "").strip()
    acad_start: Optional[int] = None
    sem_num: Optional[int] = None

    # Pattern 1: "2026/27", "2026-27", "2026-2027"
    m_yr = re.search(r"(20\d{2})\s*[/\-]\s*(\d{2,4})", term_text)
    if m_yr:
        acad_start = int(m_yr.group(1))

    tl = term_text.lower()
    if re.search(r"\b(1st|sem(?:ester)?\s*1|term\s*1|fall|autumn|s1|t1)\b", tl):
        sem_num = 1
    elif re.search(r"\b(2nd|sem(?:ester)?\s*2|term\s*2|spring|winter|s2|t2)\b", tl):
        sem_num = 2
    elif re.search(r"\b(3rd|sem(?:ester)?\s*3|term\s*3|summer|s3|t3)\b", tl):
        sem_num = 3

    # Pattern 1b: Single year with season like "Fall 2026" or "Spring 2027"
    if acad_start is None and sem_num is not None:
        m_single = re.search(r"\b(20\d{2})\b", term_text)
        if m_single:
            yr_val = int(m_single.group(1))
            # Spring/Winter/Summer belong to the academic year that started in the prior Fall
            acad_start = yr_val if sem_num == 1 else (yr_val - 1)

    # Pattern 2: PolyU / Blackboard / Moodle / D2L code like COMP2021_26271_A or 2026-27S1
    if acad_start is None or sem_num is None:
        m_cc = re.search(r"[_\-\s](\d{2})(\d{2})([123])(?:[_\-\s]|$)", course_code or "")
        if m_cc:
            y1, y2, s = int(m_cc.group(1)), int(m_cc.group(2)), int(m_cc.group(3))
            if y2 == (y1 + 1) % 100:
                acad_start = 2000 + y1
                sem_num = s
                if not term_text:
                    sem_words = {1: "1st Sem.", 2: "2nd Sem.", 3: "Summer Term"}
                    term_text = f"{sem_words.get(s, f'Sem {s}')} ({acad_start}/{y2:02d})"

    # If term_text explicitly marks a non-semester university programme, keep it in Other
    if acad_start is None and sem_num is None and re.search(r"offered by university|non[\-\s]?credit|training|orientation", tl):
        return ((99, 99), "Other", term_text)

    # Pattern 3: ISO date or Unix timestamp fallback (used by Moodle/D2L/Blackboard when term name is absent)
    if (acad_start is None or sem_num is None) and start_date_hint:
        dt: Optional[datetime] = None
        try:
            if isinstance(start_date_hint, (int, float)) or re.match(r"^\d{9,11}$", str(start_date_hint).strip()):
                ts = int(float(start_date_hint))
                if ts > 946684800:  # after year 2000
                    dt = datetime.fromtimestamp(ts)
            else:
                iso = str(start_date_hint).strip().replace("Z", "+00:00")
                m_iso = re.match(r"(\d{4})-(\d{2})-(\d{2})", iso)
                if m_iso:
                    dt = datetime(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3)))
        except Exception:
            dt = None
        if dt:
            if dt.month >= 8:
                acad_start, sem_num = dt.year, 1
            elif dt.month <= 4:
                acad_start, sem_num = dt.year - 1, 2
            else:
                acad_start, sem_num = dt.year - 1, 3
            if not term_text:
                sem_words = {1: "1st Sem.", 2: "2nd Sem.", 3: "Summer Term"}
                term_text = f"{sem_words[sem_num]} ({acad_start}/{str(acad_start + 1)[-2:]})"

    if acad_start is not None and sem_num is not None:
        year_num = acad_start - intake_year + 1
        if year_num >= 1:
            code = f"Y{year_num}S{sem_num}"
            return ((year_num, sem_num), code, term_text or code)
        else:
            code = f"{acad_start}/{str(acad_start + 1)[-2:]} S{sem_num}"
            return ((0, acad_start * 10 + sem_num), code, term_text or code)

    label = term_text if term_text else "Other Courses"
    return ((99, 99), "Other", label)


@dataclass
class CourseInfo:
    course_id: str
    course_code: str
    short_code: str
    name: str
    display_name: str
    term_name: str
    semester_sort: Tuple[int, int]
    semester_code: str
    semester_detail: str
    platform: str = "canvas"
    course_url: str = ""


@dataclass
class MaterialItem:
    file_id: str
    filename: str
    download_url: str
    size: int = 0
    content_type: str = ""
    source: str = ""          # module, folder, page, assignment, syllabus, announcement, content, dropbox
    context: str = ""         # module name / folder path / page title / section title / assignment title
    category: str = ""


def detect_platform(base_url: str, html_hint: str = "") -> str:
    """Detect LMS platform from URL heuristics and optional page HTML fingerprint."""
    u = (base_url or "").lower()
    h = (html_hint or "").lower()

    # URL checks first
    if "canvas" in u or "instructure.com" in u:
        return "canvas"
    if "blackboard" in u or "bbcdn" in u or "learn.polyu.edu.hk" in u or "/ultra" in u or "/webapps/" in u:
        return "blackboard"
    if "moodle" in u or "elearning" in u or "ilearn" in u or "buelearning" in u:
        if "moodle" in u or "buelearning" in u or "moodle" in h:
            return "moodle"
    if "brightspace" in u or ".d2l." in u or "/d2l/" in u or "desire2learn" in u:
        return "d2l"

    # HTML fingerprint checks
    if h:
        if "instructure" in h or "env = {" in h and "canvas" in h or "/api/v1/" in h:
            return "canvas"
        if "/webapps/login" in h or "/learn/api/" in h or "blackboard" in h or "bb-ultra" in h:
            return "blackboard"
        if "moodle" in h or "/login/index.php" in h or "logintoken" in h or "m.cfg" in h:
            return "moodle"
        if "/d2l/" in h or "brightspace" in h or "d2l_referrer" in h:
            return "d2l"

    # Probe live page briefly if no hint given
    if not html_hint and base_url:
        try:
            ctx = ssl.create_default_context()
            req = urllib.request.Request(base_url.rstrip("/") + "/", headers={"User-Agent": USER_AGENT})
            try:
                resp = urllib.request.urlopen(req, timeout=8, context=ctx)
            except urllib.error.URLError as ue:
                if "CERTIFICATE_VERIFY_FAILED" in str(ue):
                    unverified = ssl._create_unverified_context()
                    resp = urllib.request.urlopen(req, timeout=8, context=unverified)
                else:
                    raise
            final_u = resp.geturl().lower()
            snippet = resp.read(25000).decode("utf-8", "ignore")
            detected = detect_platform(final_u, snippet)
            if detected:
                return detected
        except Exception:
            pass

    return "canvas"


def _parse_form_inputs(form_html: str) -> Dict[str, str]:
    inputs: Dict[str, str] = {}
    for tag in re.findall(r"<input[^>]+>", form_html, re.IGNORECASE):
        t_type = re.search(r'type=["\']([^"\']+)["\']', tag, re.IGNORECASE)
        if t_type and t_type.group(1).lower() in ("submit", "button", "reset", "image"):
            continue
        nm = re.search(r'name=["\']([^"\']+)["\']', tag, re.IGNORECASE)
        if not nm:
            continue
        vl = re.search(r'value=["\']([^"\']*)["\']', tag, re.IGNORECASE)
        inputs[nm.group(1)] = html_lib.unescape(vl.group(1)) if vl else ""
    return inputs


def _filename_from_headers_or_url(headers, url: str, fallback: str = "file") -> str:
    cd = (headers.get("Content-Disposition") or "") if headers else ""
    # RFC 5987 filename*=UTF-8''...
    m_star = re.search(r"filename\*\s*=\s*[^']*''([^;\r\n]+)", cd, re.IGNORECASE)
    if m_star:
        return sanitize_filename(urllib.parse.unquote(m_star.group(1).strip(' "\'')))
    m_plain = re.search(r'filename\s*=\s*"?([^";\r\n]+)"?', cd, re.IGNORECASE)
    if m_plain:
        return sanitize_filename(urllib.parse.unquote(m_plain.group(1).strip(' "\'')))
    path_name = urllib.parse.unquote(Path(urllib.parse.urlparse(url).path).name)
    if path_name and "." in path_name:
        return sanitize_filename(path_name)
    return sanitize_filename(fallback)


class BaseLMSClient:
    """Shared HTTP, SSL, cookie, SSO, and chunked download layer for all LMS platforms."""

    platform: str = "generic"
    platform_label: str = "LMS"

    def __init__(self, base_url: str):
        parsed = urllib.parse.urlparse((base_url or "").strip())
        if not parsed.scheme:
            parsed = urllib.parse.urlparse("https://" + (base_url or "").strip())
        self.base_url = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
        self.host = parsed.netloc.lower()
        self.cookie_jar = http.cookiejar.CookieJar()
        self._ssl_verified = True
        self._opener_lock = threading.Lock()
        self._build_opener(verify_ssl=True)
        self.logged_in = False
        self.current_user: Optional[dict] = None
        self.username: str = ""
        self.password: str = ""

    def _build_opener(self, verify_ssl: bool = True):
        ctx = ssl.create_default_context() if verify_ssl else ssl._create_unverified_context()
        self._ssl_verified = verify_ssl
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=ctx),
            urllib.request.HTTPCookieProcessor(self.cookie_jar),
        )
        self.opener.addheaders = [("User-Agent", USER_AGENT)]

    def _is_same_host(self, url: str) -> bool:
        return urllib.parse.urlparse(url).netloc.lower() == self.host

    def _open(
        self,
        url: str,
        data: Optional[bytes] = None,
        headers: Optional[dict] = None,
        timeout: int = 30,
        method: Optional[str] = None,
        cancel_event: Optional[threading.Event] = None,
        retries: int = 3,
    ):
        retryable_codes = {429, 500, 502, 503, 504}
        max_attempts = max(1, retries) if data is None else 1
        last_exc: Optional[Exception] = None

        for attempt in range(max_attempts):
            if cancel_event and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled.")
            req = urllib.request.Request(url, data=data, method=method)
            req.add_header("User-Agent", USER_AGENT)
            if data is not None and (not headers or "Content-Type" not in headers):
                req.add_header("Content-Type", "application/x-www-form-urlencoded")
            if headers:
                for k, v in headers.items():
                    req.add_header(k, v)
            try:
                return self.opener.open(req, timeout=timeout)
            except urllib.error.HTTPError as exc:
                last_exc = exc
                if exc.code in retryable_codes and attempt + 1 < max_attempts:
                    delay = 0.75 * (2 ** attempt)
                    ra = exc.headers.get("Retry-After") if exc.headers else None
                    if ra and str(ra).strip().isdigit():
                        delay = min(5.0, max(0.5, float(str(ra).strip())))
                    if cancel_event:
                        if cancel_event.wait(delay):
                            raise DownloadCancelledError("Download cancelled.")
                    else:
                        time.sleep(delay)
                    continue
                raise
            except urllib.error.URLError as exc:
                last_exc = exc
                # Handle university servers with incomplete intermediate SSL cert chains gracefully
                if self._ssl_verified and "CERTIFICATE_VERIFY_FAILED" in str(exc):
                    with self._opener_lock:
                        if self._ssl_verified:
                            self._build_opener(verify_ssl=False)
                    return self.opener.open(req, timeout=timeout)
                if attempt + 1 < max_attempts:
                    delay = 0.6 * (2 ** attempt)
                    if cancel_event:
                        if cancel_event.wait(delay):
                            raise DownloadCancelledError("Download cancelled.")
                    else:
                        time.sleep(delay)
                    continue
                raise
            except (TimeoutError, socket.timeout, ConnectionResetError) as exc:
                last_exc = exc
                if attempt + 1 < max_attempts:
                    delay = 0.6 * (2 ** attempt)
                    if cancel_event:
                        if cancel_event.wait(delay):
                            raise DownloadCancelledError("Download cancelled.")
                    else:
                        time.sleep(delay)
                    continue
                raise

        if last_exc:
            raise last_exc
        raise RuntimeError(f"Failed to open {url}")

    def _parse_json_response(self, raw_bytes: bytes):
        text = raw_bytes.decode("utf-8", "ignore").lstrip()
        if text.startswith("while(1);"):
            text = text[len("while(1);") :]
        return json.loads(text)

    def api_get(self, path_or_url: str, headers: Optional[dict] = None, timeout: int = 25):
        url = (
            path_or_url
            if path_or_url.startswith(("http://", "https://"))
            else urllib.parse.urljoin(self.base_url + "/", path_or_url.lstrip("/"))
        )
        resp = self._open(url, headers=headers, timeout=timeout)
        return self._parse_json_response(resp.read())

    def import_cookies(self, cdp_cookies: List[dict]) -> None:
        """Import cookies retrieved from Edge/Chrome CDP into this client's CookieJar."""
        for c in cdp_cookies:
            name = c.get("name")
            value = c.get("value", "")
            domain = c.get("domain", "")
            if not name or not domain:
                continue
            path = c.get("path") or "/"
            secure = bool(c.get("secure", False))
            exp = c.get("expires")
            expires = int(exp) if isinstance(exp, (int, float)) and exp > 0 else None
            domain_initial_dot = domain.startswith(".")
            cookie = http.cookiejar.Cookie(
                version=0,
                name=name,
                value=value,
                port=None,
                port_specified=False,
                domain=domain,
                domain_specified=True,
                domain_initial_dot=domain_initial_dot,
                path=path,
                path_specified=True,
                secure=secure,
                expires=expires,
                discard=expires is None,
                comment=None,
                comment_url=None,
                rest={"HttpOnly": c.get("httpOnly", False)},
                rfc2109=False,
            )
            self.cookie_jar.set_cookie(cookie)

    def _follow_sso_chain(
        self,
        page: str,
        cur_url: str,
        username: str,
        password: str,
        log: Callable[[str], None] = lambda _: None,
    ) -> Tuple[str, str]:
        """Follow SAML, ADFS, Shibboleth IdP, CAS, and JS/meta redirects automatically."""
        submitted_creds = False
        for _ in range(10):
            # 1. SAML auto-submit form (only match actual SAMLRequest/SAMLResponse input fields, not ?SAMLRequest= URL params!)
            if re.search(r'<input[^>]*name=["\']SAML(?:Request|Response)["\']', page, re.IGNORECASE):
                m_saml = re.search(
                    r'<form[^>]*action=["\']([^"\']+)["\'][^>]*>(.*?)</form>',
                    page,
                    re.S | re.IGNORECASE,
                )
                if m_saml and re.search(r'name=["\']SAML(?:Request|Response)["\']', m_saml.group(2), re.IGNORECASE):
                    act = urllib.parse.urljoin(cur_url, html_lib.unescape(m_saml.group(1)))
                    inputs = _parse_form_inputs(m_saml.group(2))
                    log("Completing SAML handoff ...")
                    resp = self._open(act, data=urllib.parse.urlencode(inputs).encode("utf-8"))
                    page = resp.read().decode("utf-8", "ignore")
                    cur_url = resp.geturl()
                    continue

            # 2. ADFS login form (PolyU ADFS & generic university ADFS)
            if not submitted_creds and ('id="loginForm"' in page or 'name="UserName"' in page):
                m_adfs = re.search(
                    r'<form[^>]*action=["\']([^"\']+)["\'][^>]*>(.*?)</form>',
                    page,
                    re.S | re.IGNORECASE,
                )
                if m_adfs:
                    act = urllib.parse.urljoin(cur_url, html_lib.unescape(m_adfs.group(1)))
                    adfs_user = username
                    if "adfs.polyu.edu.hk" in cur_url.lower() and not re.search(r"[@\\]", username):
                        adfs_user = f"hh\\{username}"
                    payload = {
                        "UserName": adfs_user,
                        "Password": password,
                        "AuthMethod": "FormsAuthentication",
                        "Kmsi": "true",
                    }
                    log(f"Signing in via ADFS SSO as {username} ...")
                    resp = self._open(act, data=urllib.parse.urlencode(payload).encode("utf-8"))
                    page = resp.read().decode("utf-8", "ignore")
                    cur_url = resp.geturl()
                    submitted_creds = True
                    continue

            # 3. Shibboleth IdP login form (j_username / j_password)
            if not submitted_creds and "j_username" in page:
                m_idp = re.search(
                    r'<form[^>]*action=["\']([^"\']+)["\'][^>]*>(.*?)</form>',
                    page,
                    re.S | re.IGNORECASE,
                )
                if m_idp:
                    act = urllib.parse.urljoin(cur_url, html_lib.unescape(m_idp.group(1)))
                    payload = _parse_form_inputs(m_idp.group(2))
                    payload["j_username"] = username
                    payload["j_password"] = password
                    payload["_eventId_proceed"] = ""
                    log(f"Signing in via Shibboleth IdP as {username} ...")
                    resp = self._open(act, data=urllib.parse.urlencode(payload).encode("utf-8"))
                    page = resp.read().decode("utf-8", "ignore")
                    cur_url = resp.geturl()
                    submitted_creds = True
                    continue

            # 4. CAS SSO login form (execution / lt + username + password)
            if not submitted_creds and 'name="execution"' in page and 'name="username"' in page and 'name="password"' in page:
                m_cas = re.search(
                    r'<form[^>]*action=["\']([^"\']+)["\'][^>]*>(.*?)</form>',
                    page,
                    re.S | re.IGNORECASE,
                )
                if m_cas:
                    act = urllib.parse.urljoin(cur_url, html_lib.unescape(m_cas.group(1)))
                    payload = _parse_form_inputs(m_cas.group(2))
                    payload["username"] = username
                    payload["password"] = password
                    payload.setdefault("_eventId", "submit")
                    log(f"Signing in via CAS SSO as {username} ...")
                    resp = self._open(act, data=urllib.parse.urlencode(payload).encode("utf-8"))
                    page = resp.read().decode("utf-8", "ignore")
                    cur_url = resp.geturl()
                    submitted_creds = True
                    continue

            # 5. Meta refresh redirect
            m_meta = re.search(
                r'<meta[^>]*http-equiv=["\']refresh["\'][^>]*content=["\'][^"\']*url=([^"\';\s]+)',
                page,
                re.IGNORECASE,
            )
            if m_meta:
                nxt = urllib.parse.urljoin(cur_url, html_lib.unescape(m_meta.group(1)))
                if nxt != cur_url:
                    resp = self._open(nxt)
                    page = resp.read().decode("utf-8", "ignore")
                    cur_url = resp.geturl()
                    continue

            break

        # Surface ADFS error message cleanly if authentication failed
        err_match = re.search(r'id=["\']errorText["\'][^>]*>(.*?)</', page, re.S | re.IGNORECASE)
        if err_match:
            err_msg = re.sub(r"<[^>]+>", "", html_lib.unescape(err_match.group(1))).strip()
            if err_msg:
                raise RuntimeError(f"Login failed: {err_msg}")

        return page, cur_url

    def _verify_session(self) -> Optional[dict]:
        raise NotImplementedError

    def login(self, username: str, password: str, log: Callable[[str], None] = lambda _: None) -> dict:
        raise NotImplementedError

    def finalize_browser_login(self, log: Callable[[str], None] = lambda _: None) -> dict:
        user = self._verify_session()
        if not user:
            raise RuntimeError(
                f"Could not verify {self.platform_label} session after browser sign-in. "
                "Please make sure you reached your courses dashboard before closing the browser."
            )
        self.logged_in = True
        self.current_user = user
        log(f"Signed in to {self.platform_label} as {user.get('name', 'Student')}.")
        return user

    def get_courses(self, intake_year: int) -> List[CourseInfo]:
        raise NotImplementedError

    def discover_materials(
        self,
        course: CourseInfo,
        log: Callable[[str], None] = lambda _: None,
        cancel_event: Optional[threading.Event] = None,
    ) -> List[MaterialItem]:
        raise NotImplementedError

    def fetch_course_notes(
        self,
        course: CourseInfo,
        cancel_event: Optional[threading.Event] = None,
    ) -> dict:
        """Optional rich Markdown exports: syllabus_md, announcements, assignments, pages, discussions."""
        return {"syllabus_md": "", "announcements": [], "assignments": [], "pages": [], "discussions": []}

    def fetch_course_deadlines(
        self,
        course: CourseInfo,
        cancel_event: Optional[threading.Event] = None,
    ) -> List[dict]:
        """Optional assignment/quiz deadlines for RFC 5545 .ics calendar export."""
        return []

    def download_to_file(
        self,
        url: str,
        dest_path: Path,
        timeout: int = 120,
        cancel_event: Optional[threading.Event] = None,
    ) -> int:
        if cancel_event and cancel_event.is_set():
            raise DownloadCancelledError("Download cancelled.")
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        resp = self._open(url, timeout=timeout, cancel_event=cancel_event, retries=3)
        total = 0
        tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")
        try:
            with open(tmp_path, "wb") as out:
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
                    out.write(chunk)
                    total += len(chunk)
            if cancel_event and cancel_event.is_set():
                raise DownloadCancelledError("Download cancelled.")
            if dest_path.exists():
                dest_path.unlink()
            tmp_path.replace(dest_path)
        except Exception:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except Exception:
                    pass
            raise
        return total


# =============================================================================
# 1. CANVAS LMS CLIENT
# =============================================================================

class CanvasClient(BaseLMSClient):
    platform = "canvas"
    platform_label = "Canvas"

    def _verify_session(self) -> Optional[dict]:
        try:
            data = self.api_get("/api/v1/users/self")
            if isinstance(data, dict) and data.get("id"):
                return data
        except Exception:
            return None
        return None

    def api_get_paginated(self, path: str, timeout: int = 25) -> list:
        url = (
            path
            if path.startswith(("http://", "https://"))
            else self.base_url + path
        )
        results = []
        visited: Set[str] = set()
        while url and url not in visited:
            visited.add(url)
            resp = self._open(url, timeout=timeout)
            data = self._parse_json_response(resp.read())
            if isinstance(data, list):
                results.extend(data)
            else:
                break
            link_header = resp.headers.get("Link", "")
            next_url = None
            for part in link_header.split(","):
                if 'rel="next"' in part:
                    m = re.search(r"<([^>]+)>", part)
                    if m:
                        next_url = m.group(1)
                        break
            url = next_url
        return results

    def login(self, username: str, password: str, log: Callable[[str], None] = lambda _: None) -> dict:
        username = username.strip()
        if not username or not password:
            raise ValueError("Username and password are required.")

        log(f"Connecting to Canvas ({self.base_url}) ...")
        resp = self._open(self.base_url + "/")
        page = resp.read().decode("utf-8", "ignore")
        cur_url = resp.geturl()

        if self._is_same_host(cur_url) and "/login" not in cur_url.lower():
            user = self._verify_session()
            if user:
                self.logged_in = True
                self.current_user = user
                self.username = username
                self.password = password
                return user

        # Native Canvas login form (/login/canvas)
        if "pseudonym_session[unique_id]" in page:
            m_f = re.search(r'<form[^>]*action=["\']([^"\']+)["\'][^>]*>(.*?)</form>', page, re.S | re.I)
            if m_f:
                act = urllib.parse.urljoin(cur_url, html_lib.unescape(m_f.group(1)))
                payload = _parse_form_inputs(m_f.group(2))
                payload["pseudonym_session[unique_id]"] = username
                payload["pseudonym_session[password]"] = password
                payload["pseudonym_session[remember_me]"] = "1"
                log(f"Signing in to Canvas as {username} ...")
                resp2 = self._open(act, data=urllib.parse.urlencode(payload).encode("utf-8"))
                page = resp2.read().decode("utf-8", "ignore")
                cur_url = resp2.geturl()

        # ADFS / Shibboleth / CAS / SAML SSO chain
        page, cur_url = self._follow_sso_chain(page, cur_url, username, password, log=log)

        user = self._verify_session()
        if not user:
            raise RuntimeError(
                "Canvas sign-in did not complete. Check your NetID/password, or use 'Sign in via browser' if your school uses 2FA."
            )

        self.logged_in = True
        self.current_user = user
        self.username = username
        self.password = password
        log(f"Signed in to Canvas as {user.get('name', username)}.")
        return user

    def get_courses(self, intake_year: int) -> List[CourseInfo]:
        raw_courses = self.api_get_paginated(
            "/api/v1/courses?include[]=term&state[]=available&state[]=completed&per_page=100"
        )
        courses: List[CourseInfo] = []
        seen_ids: Set[str] = set()
        for c in raw_courses:
            cid = str(c.get("id") or "").strip()
            if not cid or cid in seen_ids:
                continue
            if c.get("access_restricted_by_date"):
                continue
            name = (c.get("name") or "").strip()
            if not name:
                continue
            seen_ids.add(cid)
            raw_code = (c.get("course_code") or "").strip()
            short_code = extract_course_code(raw_code, name)
            term_name = ((c.get("term") or {}).get("name") or "").strip()
            sem_sort, sem_code, sem_detail = parse_semester_label(
                term_name, raw_code, intake_year, start_date_hint=c.get("start_at")
            )
            display_name = format_course_display_name(raw_code, name)
            courses.append(
                CourseInfo(
                    course_id=cid,
                    course_code=raw_code,
                    short_code=short_code,
                    name=name,
                    display_name=display_name,
                    term_name=term_name,
                    semester_sort=sem_sort,
                    semester_code=sem_code,
                    semester_detail=sem_detail,
                    platform="canvas",
                    course_url=f"{self.base_url}/courses/{cid}",
                )
            )
        courses.sort(key=lambda x: (x.semester_sort, x.short_code, x.display_name))
        return courses

    def _extract_file_ids_from_html(self, html_text: str) -> List[str]:
        if not html_text:
            return []
        cleaned = re.sub(r"<img\b[^>]*>", "", html_text, flags=re.IGNORECASE)
        ids: List[str] = []
        seen: Set[str] = set()
        for m in re.finditer(r"(?:/courses/\d+)?/files/(\d+)", cleaned):
            fid = m.group(1)
            if fid not in seen:
                seen.add(fid)
                ids.append(fid)
        return ids

    def _fetch_file_meta(self, course_id: str, file_id: str) -> Optional[dict]:
        for endpoint in (
            f"/api/v1/courses/{course_id}/files/{file_id}",
            f"/api/v1/files/{file_id}",
        ):
            try:
                meta = self.api_get(endpoint)
                if isinstance(meta, dict) and meta.get("id"):
                    return meta
            except Exception:
                continue
        return None

    def discover_materials(
        self,
        course: CourseInfo,
        log: Callable[[str], None] = lambda _: None,
        cancel_event: Optional[threading.Event] = None,
    ) -> List[MaterialItem]:
        cid = course.course_id
        found: Dict[str, MaterialItem] = {}

        def cancelled() -> bool:
            return bool(cancel_event and cancel_event.is_set())

        def register_file_meta(meta: dict, source: str, context: str):
            fid = str(meta.get("id") or "")
            if not fid:
                return
            url = meta.get("url") or f"{self.base_url}/files/{fid}/download?download_frd=1"
            fname = sanitize_filename(meta.get("display_name") or meta.get("filename") or f"file_{fid}")
            if fid in found:
                existing = found[fid]
                if existing.source in ("folder", "announcement") and source in ("module", "assignment", "page"):
                    existing.source = source
                    existing.context = context
                return
            found[fid] = MaterialItem(
                file_id=fid,
                filename=fname,
                download_url=url,
                size=int(meta.get("size") or 0),
                content_type=meta.get("content-type") or "",
                source=source,
                context=context,
            )

        def register_file_id(fid: str, source: str, context: str):
            if cancelled():
                return
            if fid in found:
                existing = found[fid]
                if existing.source in ("folder", "announcement") and source in ("module", "assignment", "page"):
                    existing.source = source
                    existing.context = context
                return
            meta = self._fetch_file_meta(cid, fid)
            if meta:
                register_file_meta(meta, source, context)

        # 1. Modules
        log(f"  Scanning Modules for {course.short_code} ...")
        try:
            modules = self.api_get_paginated(f"/api/v1/courses/{cid}/modules?include[]=items&per_page=100")
            for mod in modules:
                if cancelled():
                    return []
                mod_name = (mod.get("name") or "").strip()
                items = mod.get("items") or []
                items_count = int(mod.get("items_count") or 0)
                if (not items or len(items) < items_count) and mod.get("items_url"):
                    try:
                        sep = "&" if "?" in mod["items_url"] else "?"
                        items = self.api_get_paginated(f"{mod['items_url']}{sep}per_page=100")
                    except Exception:
                        pass
                for it in items:
                    if cancelled():
                        return []
                    itype = it.get("type")
                    title = (it.get("title") or "").strip()
                    ctx = f"{mod_name} / {title}" if title else mod_name
                    if itype == "File":
                        if it.get("content_id"):
                            register_file_id(str(it["content_id"]), "module", ctx)
                        elif it.get("url"):
                            m_fid = re.search(r"/files/(\d+)", it["url"])
                            if m_fid:
                                register_file_id(m_fid.group(1), "module", ctx)
                    elif itype == "Page" and it.get("url"):
                        try:
                            pg = self.api_get(it["url"])
                            for fid in self._extract_file_ids_from_html(pg.get("body") or ""):
                                if cancelled():
                                    return []
                                register_file_id(fid, "page", ctx)
                        except Exception:
                            pass
                    elif itype == "Assignment" and it.get("url"):
                        try:
                            asgn = self.api_get(it["url"])
                            for fid in self._extract_file_ids_from_html(asgn.get("description") or ""):
                                if cancelled():
                                    return []
                                register_file_id(fid, "assignment", ctx)
                        except Exception:
                            pass
        except Exception:
            pass

        if cancelled():
            return []

        # 2. Course Files & Folders
        log(f"  Scanning Files & Folders for {course.short_code} ...")
        try:
            folders = self.api_get_paginated(f"/api/v1/courses/{cid}/folders?per_page=100")
            folder_map = {fl.get("id"): (fl.get("full_name") or "") for fl in folders}
            files = self.api_get_paginated(f"/api/v1/courses/{cid}/files?per_page=100")
            for fmeta in files:
                if cancelled():
                    return []
                register_file_meta(fmeta, "folder", folder_map.get(fmeta.get("folder_id"), ""))
        except Exception:
            pass

        if cancelled():
            return []

        # 3. Pages
        log(f"  Scanning Pages for {course.short_code} ...")
        try:
            pages = self.api_get_paginated(f"/api/v1/courses/{cid}/pages?per_page=100")
            for pg_summary in pages:
                if cancelled():
                    return []
                slug = pg_summary.get("url")
                pg_title = (pg_summary.get("title") or "").strip()
                if not slug:
                    continue
                try:
                    pg = self.api_get(f"/api/v1/courses/{cid}/pages/{urllib.parse.quote(slug)}")
                    for fid in self._extract_file_ids_from_html(pg.get("body") or ""):
                        if cancelled():
                            return []
                        register_file_id(fid, "page", pg_title)
                except Exception:
                    pass
        except Exception:
            pass

        if cancelled():
            return []

        # 4. Assignments
        log(f"  Scanning Assignments for {course.short_code} ...")
        try:
            assignments = self.api_get_paginated(f"/api/v1/courses/{cid}/assignments?per_page=100")
            for asgn in assignments:
                if cancelled():
                    return []
                atitle = (asgn.get("name") or "").strip()
                for fid in self._extract_file_ids_from_html(asgn.get("description") or ""):
                    if cancelled():
                        return []
                    register_file_id(fid, "assignment", atitle)
        except Exception:
            pass

        if cancelled():
            return []

        # 5. Quizzes, Syllabus, Announcements
        for endpoint, src, body_key, title_key in (
            (f"/api/v1/courses/{cid}/quizzes?per_page=50", "quiz", "description", "title"),
            (f"/api/v1/courses/{cid}/discussion_topics?only_announcements=true&per_page=50", "announcement", "message", "title"),
        ):
            try:
                rows = self.api_get_paginated(endpoint)
                for row in rows:
                    if cancelled():
                        return []
                    title = (row.get(title_key) or "").strip()
                    for att in row.get("attachments") or []:
                        if cancelled():
                            return []
                        register_file_meta(att, src, title)
                    for fid in self._extract_file_ids_from_html(row.get(body_key) or ""):
                        if cancelled():
                            return []
                        register_file_id(fid, src, title)
            except Exception:
                pass

        if not cancelled():
            try:
                cdetail = self.api_get(f"/api/v1/courses/{cid}?include[]=syllabus_body")
                for fid in self._extract_file_ids_from_html(cdetail.get("syllabus_body") or ""):
                    if cancelled():
                        return []
                    register_file_id(fid, "syllabus", "Syllabus")
            except Exception:
                pass

        return list(found.values())

    def fetch_course_notes(
        self,
        course: CourseInfo,
        cancel_event: Optional[threading.Event] = None,
    ) -> dict:
        """Fetch Canvas syllabus, announcements, assignment briefs, course pages, and discussions as Markdown."""
        cid = course.course_id
        out = {"syllabus_md": "", "announcements": [], "assignments": [], "pages": [], "discussions": []}

        def cancelled() -> bool:
            return bool(cancel_event and cancel_event.is_set())

        if cancelled():
            return out
        try:
            cdetail = self.api_get(f"/api/v1/courses/{cid}?include[]=syllabus_body")
            out["syllabus_md"] = html_to_markdown(cdetail.get("syllabus_body") or "")
        except Exception:
            pass

        if cancelled():
            return out
        try:
            anns = self.api_get_paginated(
                f"/api/v1/courses/{cid}/discussion_topics?only_announcements=true&per_page=50"
            )
            for row in anns:
                if cancelled():
                    return out
                body_md = html_to_markdown(row.get("message") or "")
                title = (row.get("title") or "Announcement").strip()
                if not body_md and not title:
                    continue
                author = (row.get("user_name") or (row.get("author") or {}).get("display_name") or "").strip()
                posted = (row.get("posted_at") or row.get("created_at") or "")[:10]
                out["announcements"].append(
                    {"title": title, "posted_at": posted, "author": author, "body_md": body_md}
                )
        except Exception:
            pass

        if cancelled():
            return out
        try:
            asgns = self.api_get_paginated(f"/api/v1/courses/{cid}/assignments?per_page=100")
            for a in asgns:
                if cancelled():
                    return out
                title = (a.get("name") or "").strip()
                body_md = html_to_markdown(a.get("description") or "")
                if not title or len(body_md) < 20:
                    continue
                due = (a.get("due_at") or "")[:16].replace("T", " ")
                pts = a.get("points_possible")
                out["assignments"].append(
                    {"title": title, "due_at": due, "points": pts, "body_md": body_md}
                )
        except Exception:
            pass

        if cancelled():
            return out
        # Course Wiki Pages (capped to 25 published pages so scans remain fast)
        try:
            pages = self.api_get_paginated(f"/api/v1/courses/{cid}/pages?per_page=50")
            for p in pages[:25]:
                if cancelled():
                    return out
                slug = p.get("url")
                title = (p.get("title") or "").strip()
                if not slug or not title:
                    continue
                try:
                    detail = self.api_get(f"/api/v1/courses/{cid}/pages/{urllib.parse.quote(str(slug))}")
                    body_md = html_to_markdown(detail.get("body") or "")
                    if len(body_md) >= 25:
                        out["pages"].append(
                            {
                                "title": title,
                                "updated_at": (detail.get("updated_at") or "")[:10],
                                "body_md": body_md,
                            }
                        )
                except Exception:
                    continue
        except Exception:
            pass

        if cancelled():
            return out
        # Non-announcement Discussion Topics
        try:
            topics = self.api_get_paginated(f"/api/v1/courses/{cid}/discussion_topics?per_page=50")
            for row in topics[:30]:
                if cancelled():
                    return out
                if row.get("is_announcement"):
                    continue
                title = (row.get("title") or "").strip()
                body_md = html_to_markdown(row.get("message") or "")
                if not title or len(body_md) < 15:
                    continue
                author = (row.get("user_name") or (row.get("author") or {}).get("display_name") or "").strip()
                posted = (row.get("posted_at") or row.get("created_at") or "")[:10]
                out["discussions"].append(
                    {"title": title, "posted_at": posted, "author": author, "body_md": body_md}
                )
        except Exception:
            pass

        return out

    def fetch_course_deadlines(
        self,
        course: CourseInfo,
        cancel_event: Optional[threading.Event] = None,
    ) -> List[dict]:
        """Fetch Canvas assignments & quizzes that have due dates for .ics calendar export."""
        cid = course.course_id
        deadlines: List[dict] = []
        seen: Set[str] = set()
        if cancel_event and cancel_event.is_set():
            return deadlines
        try:
            asgns = self.api_get_paginated(f"/api/v1/courses/{cid}/assignments?per_page=100")
            for a in asgns:
                if cancel_event and cancel_event.is_set():
                    return deadlines
                due_at = (a.get("due_at") or "").strip()
                title = (a.get("name") or "").strip()
                if not due_at or not title:
                    continue
                uid = f"canvas-{cid}-asgn-{a.get('id', title)}"
                if uid in seen:
                    continue
                seen.add(uid)
                desc = html_to_markdown(a.get("description") or "")[:400]
                deadlines.append(
                    {
                        "uid": uid,
                        "course_code": course.short_code,
                        "course_name": course.display_name,
                        "title": title,
                        "kind": "Assignment",
                        "due_at": due_at,
                        "points": a.get("points_possible"),
                        "url": a.get("html_url") or course.course_url,
                        "description": desc,
                    }
                )
        except Exception:
            pass
        try:
            quizzes = self.api_get_paginated(f"/api/v1/courses/{cid}/quizzes?per_page=50")
            for q in quizzes:
                if cancel_event and cancel_event.is_set():
                    return deadlines
                due_at = (q.get("due_at") or "").strip()
                title = (q.get("title") or "").strip()
                if not due_at or not title:
                    continue
                asgn_id = q.get("assignment_id")
                uid = f"canvas-{cid}-asgn-{asgn_id}" if asgn_id else f"canvas-{cid}-quiz-{q.get('id', title)}"
                if uid in seen:
                    continue
                seen.add(uid)
                deadlines.append(
                    {
                        "uid": uid,
                        "course_code": course.short_code,
                        "course_name": course.display_name,
                        "title": title,
                        "kind": "Quiz",
                        "due_at": due_at,
                        "points": q.get("points_possible"),
                        "url": q.get("html_url") or course.course_url,
                        "description": html_to_markdown(q.get("description") or "")[:400],
                    }
                )
        except Exception:
            pass
        deadlines.sort(key=lambda d: d.get("due_at") or "")
        return deadlines
# =============================================================================

class BlackboardClient(BaseLMSClient):
    platform = "blackboard"
    platform_label = "Blackboard"

    def _verify_session(self) -> Optional[dict]:
        for ep in ("/learn/api/public/v1/users/me", "/learn/api/v1/users/me"):
            try:
                data = self.api_get(ep)
                if isinstance(data, dict) and data.get("id"):
                    nm = data.get("name") or {}
                    full_name = (
                        f"{nm.get('given', '')} {nm.get('family', '')}".strip()
                        if isinstance(nm, dict)
                        else str(nm or "")
                    )
                    return {
                        "id": str(data["id"]),
                        "name": full_name or data.get("userName") or "Student",
                        "userName": data.get("userName") or "",
                    }
            except Exception:
                continue
        return None

    def _bb_paginated(self, path: str, timeout: int = 25) -> list:
        url = path if path.startswith(("http://", "https://")) else self.base_url + path
        out = []
        visited: Set[str] = set()
        while url and url not in visited:
            visited.add(url)
            data = self.api_get(url, timeout=timeout)
            if isinstance(data, dict):
                out.extend(data.get("results") or [])
                nxt = (data.get("paging") or {}).get("nextPage")
                url = urllib.parse.urljoin(self.base_url + "/", nxt.lstrip("/")) if nxt else None
            elif isinstance(data, list):
                out.extend(data)
                break
            else:
                break
        return out

    def login(self, username: str, password: str, log: Callable[[str], None] = lambda _: None) -> dict:
        username = username.strip()
        if not username or not password:
            raise ValueError("Username and password are required.")

        log(f"Connecting to Blackboard ({self.base_url}) ...")
        resp = self._open(self.base_url + "/")
        page = resp.read().decode("utf-8", "ignore")
        cur_url = resp.geturl()

        user = self._verify_session()
        if user:
            self.logged_in = True
            self.current_user = user
            self.username = username
            self.password = password
            return user

        # 1. Prefer SAML SSO link if advertised on Blackboard login page (e.g. PolyU / CUHK / institutional SSO)
        saml_link = re.search(
            r'href=["\']([^"\']*auth-saml/saml/login[^"\']*)["\']', page, re.IGNORECASE
        )
        if saml_link:
            sso_url = urllib.parse.urljoin(cur_url, html_lib.unescape(saml_link.group(1)))
            log("Following Blackboard SAML SSO ...")
            r_sso = self._open(sso_url)
            p_sso = r_sso.read().decode("utf-8", "ignore")
            self._follow_sso_chain(p_sso, r_sso.geturl(), username, password, log=log)
            user = self._verify_session()

        # 2. Fallback: native Blackboard /webapps/login/ form
        if not user and "/webapps/login/" in page:
            m_f = re.search(
                r'<form[^>]*action=["\']([^"\']*webapps/login[^"\']*)["\'][^>]*>(.*?)</form>',
                page,
                re.S | re.IGNORECASE,
            )
            if m_f:
                act = urllib.parse.urljoin(cur_url, html_lib.unescape(m_f.group(1)))
                payload = _parse_form_inputs(m_f.group(2))
                payload["user_id"] = username
                payload["password"] = password
                payload["action"] = "login"
                payload.setdefault("new_loc", "")
                log(f"Signing in to Blackboard as {username} ...")
                r2 = self._open(act, data=urllib.parse.urlencode(payload).encode("utf-8"))
                p2 = r2.read().decode("utf-8", "ignore")
                self._follow_sso_chain(p2, r2.geturl(), username, password, log=log)
                user = self._verify_session()

        # 3. Direct SSO redirect fallback (if landing page already redirected to IdP/ADFS/CAS)
        if not user and not self._is_same_host(cur_url):
            self._follow_sso_chain(page, cur_url, username, password, log=log)
            user = self._verify_session()

        if not user:
            raise RuntimeError(
                "Blackboard sign-in did not complete. Verify your credentials, or use 'Sign in via browser' if your school uses 2FA."
            )

        self.logged_in = True
        self.current_user = user
        self.username = username
        self.password = password
        log(f"Signed in to Blackboard as {user.get('name', username)}.")
        return user

    def get_courses(self, intake_year: int) -> List[CourseInfo]:
        uid = (self.current_user or {}).get("id") or "me"
        memberships = []
        for ep in (
            f"/learn/api/public/v1/users/{uid}/courses?expand=course&limit=200",
            f"/learn/api/v1/users/{uid}/memberships?expand=course.effectiveAvailability,course.courseId,course.term&limit=200",
            f"/learn/api/public/v1/users/me/courses?expand=course&limit=200",
        ):
            try:
                memberships = self._bb_paginated(ep)
                if memberships:
                    break
            except Exception:
                continue

        term_cache: Dict[str, str] = {}
        courses: List[CourseInfo] = []
        seen: Set[str] = set()

        for m in memberships:
            course_obj = m.get("course") or {}
            cid = str(m.get("courseId") or course_obj.get("id") or "").strip()
            if not cid or cid in seen:
                continue
            if not course_obj.get("name"):
                try:
                    course_obj = self.api_get(f"/learn/api/public/v1/courses/{cid}")
                except Exception:
                    continue
            name = (course_obj.get("name") or "").strip()
            if not name:
                continue
            seen.add(cid)

            raw_code = (course_obj.get("courseId") or course_obj.get("externalId") or "").strip()
            term_name = ""
            if isinstance(course_obj.get("term"), dict):
                term_name = (course_obj["term"].get("name") or "").strip()
            elif course_obj.get("termId"):
                tid = str(course_obj["termId"])
                if tid not in term_cache:
                    try:
                        t_obj = self.api_get(f"/learn/api/public/v1/terms/{tid}")
                        term_cache[tid] = (t_obj.get("name") or "").strip()
                    except Exception:
                        term_cache[tid] = ""
                term_name = term_cache[tid]

            avail = course_obj.get("availability") or {}
            start_hint = ((avail.get("duration") or {}).get("start")) or course_obj.get("created")
            short_code = extract_course_code(raw_code, name)
            sem_sort, sem_code, sem_detail = parse_semester_label(
                term_name, raw_code, intake_year, start_date_hint=start_hint
            )
            courses.append(
                CourseInfo(
                    course_id=cid,
                    course_code=raw_code,
                    short_code=short_code,
                    name=name,
                    display_name=format_course_display_name(raw_code, name),
                    term_name=term_name,
                    semester_sort=sem_sort,
                    semester_code=sem_code,
                    semester_detail=sem_detail,
                    platform="blackboard",
                    course_url=f"{self.base_url}/ultra/courses/{cid}/outline",
                )
            )

        courses.sort(key=lambda x: (x.semester_sort, x.short_code, x.display_name))
        return courses

    def discover_materials(
        self,
        course: CourseInfo,
        log: Callable[[str], None] = lambda _: None,
        cancel_event: Optional[threading.Event] = None,
    ) -> List[MaterialItem]:
        cid = course.course_id
        found: Dict[str, MaterialItem] = {}

        def cancelled() -> bool:
            return bool(cancel_event and cancel_event.is_set())

        def add_item(key: str, fname: str, url: str, source: str, context: str, size: int = 0):
            if key in found or not url:
                return
            found[key] = MaterialItem(
                file_id=key,
                filename=sanitize_filename(fname),
                download_url=url,
                size=size,
                source=source,
                context=context,
            )

        def extract_embedded_links(html_body: str, source: str, context: str):
            if not html_body:
                return
            cleaned = re.sub(r"<img\b[^>]*>", "", html_body, flags=re.IGNORECASE)
            for m in re.finditer(
                r'href=["\']([^"\']*(?:bbcswebdav|xid-\d+|/courses/[^"\']+/attachments/)[^"\']*)["\']',
                cleaned,
                re.IGNORECASE,
            ):
                href = urllib.parse.urljoin(self.base_url + "/", html_lib.unescape(m.group(1)).lstrip("/"))
                fname = urllib.parse.unquote(Path(urllib.parse.urlparse(href).path).name)
                if fname and "." in fname:
                    add_item(href, fname, href, source, context)

        def walk_contents(content_list: list, parent_ctx: str, depth: int = 0):
            if depth > 6 or cancelled():
                return
            for node in content_list:
                if cancelled():
                    return
                node_id = str(node.get("id") or "")
                title = (node.get("title") or "").strip()
                handler_id = ((node.get("contentHandler") or {}).get("id") or "").lower()
                ctx = f"{parent_ctx} / {title}" if (parent_ctx and title) else (title or parent_ctx)

                src = "assignment" if ("assignment" in handler_id or "assessment" in handler_id) else "content"

                # Direct embedded file in contentHandler (Ultra file items)
                ch_file = (node.get("contentHandler") or {}).get("file") or {}
                if ch_file.get("fileName") and node_id:
                    # Try attachments endpoint for official download link
                    pass

                # Embedded links in HTML body
                extract_embedded_links(node.get("body") or "", src, ctx)

                # Attachments API (works on both Ultra & Original)
                if node_id:
                    try:
                        atts = self._bb_paginated(
                            f"/learn/api/public/v1/courses/{cid}/contents/{node_id}/attachments"
                        )
                        for att in atts:
                            if cancelled():
                                return
                            att_id = str(att.get("id") or "")
                            fname = att.get("fileName") or title or f"file_{att_id}"
                            dl_url = f"{self.base_url}/learn/api/public/v1/courses/{cid}/contents/{node_id}/attachments/{att_id}/download"
                            add_item(f"{node_id}:{att_id}", fname, dl_url, src, ctx)
                    except Exception:
                        pass

                # Recurse into folders / learning modules
                if node_id and (node.get("hasChildren") or "folder" in handler_id or "module" in handler_id):
                    try:
                        children = self._bb_paginated(
                            f"/learn/api/public/v1/courses/{cid}/contents/{node_id}/children?limit=200"
                        )
                        if children:
                            walk_contents(children, ctx, depth + 1)
                    except Exception:
                        pass

        log(f"  Scanning Blackboard content for {course.short_code} ...")
        try:
            top_contents = self._bb_paginated(f"/learn/api/public/v1/courses/{cid}/contents?limit=200")
            walk_contents(top_contents, "")
        except Exception:
            pass

        if not cancelled():
            log(f"  Scanning Blackboard announcements for {course.short_code} ...")
            try:
                anns = self._bb_paginated(f"/learn/api/public/v1/courses/{cid}/announcements?limit=100")
                for ann in anns:
                    if cancelled():
                        return []
                    extract_embedded_links(ann.get("body") or "", "announcement", ann.get("title") or "")
            except Exception:
                pass

        return list(found.values())

    def fetch_course_notes(
        self,
        course: CourseInfo,
        cancel_event: Optional[threading.Event] = None,
    ) -> dict:
        cid = course.course_id
        out = {"syllabus_md": "", "announcements": [], "assignments": [], "pages": [], "discussions": []}
        if cancel_event and cancel_event.is_set():
            return out
        try:
            anns = self._bb_paginated(f"/learn/api/public/v1/courses/{cid}/announcements?limit=100")
            for ann in anns:
                if cancel_event and cancel_event.is_set():
                    return out
                title = (ann.get("title") or "Announcement").strip()
                body_md = html_to_markdown(ann.get("body") or "")
                posted = (ann.get("created") or ann.get("modified") or "")[:10]
                if body_md:
                    out["announcements"].append(
                        {"title": title, "posted_at": posted, "author": "", "body_md": body_md}
                    )
        except Exception:
            pass
        return out

    def fetch_course_deadlines(
        self,
        course: CourseInfo,
        cancel_event: Optional[threading.Event] = None,
    ) -> List[dict]:
        """Fetch Blackboard gradebook column due dates for .ics calendar export."""
        cid = course.course_id
        deadlines: List[dict] = []
        if cancel_event and cancel_event.is_set():
            return deadlines
        try:
            cols = self._bb_paginated(f"/learn/api/public/v2/courses/{cid}/gradebook/columns?limit=100")
            for col in cols:
                if cancel_event and cancel_event.is_set():
                    return deadlines
                due = ((col.get("grading") or {}).get("due") or "").strip()
                title = (col.get("name") or "").strip()
                if not due or not title:
                    continue
                deadlines.append(
                    {
                        "uid": f"bb-{cid}-{col.get('id', title)}",
                        "course_code": course.short_code,
                        "course_name": course.display_name,
                        "title": title,
                        "kind": "Assignment",
                        "due_at": due,
                        "points": (col.get("score") or {}).get("possible"),
                        "url": course.course_url,
                        "description": (col.get("description") or "")[:400],
                    }
                )
        except Exception:
            pass
        deadlines.sort(key=lambda d: d.get("due_at") or "")
        return deadlines


# =============================================================================
# 3. MOODLE CLIENT (Moodle 3.x / 4.x / 5.x)
# =============================================================================

class MoodleClient(BaseLMSClient):
    platform = "moodle"
    platform_label = "Moodle"

    def __init__(self, base_url: str):
        super().__init__(base_url)
        self.sesskey: str = ""

    def _extract_sesskey_and_user(self, html_text: str) -> Tuple[str, str]:
        sk = ""
        m_sk = re.search(r'"sesskey"\s*:\s*"([^"]+)"', html_text) or re.search(
            r'sesskey=([A-Za-z0-9]+)', html_text
        )
        if m_sk:
            sk = m_sk.group(1)
        user_name = ""
        for pat in (
            r'class=["\'][^"\']*usertext[^"\']*["\'][^>]*>(.*?)<',
            r'data-userid=["\']\d+["\'][^>]*title=["\']([^"\']+)["\']',
            r'aria-label=["\']User menu["\'][^>]*>.*?<span[^>]*>(.*?)</span>',
        ):
            m_u = re.search(pat, html_text, re.S | re.IGNORECASE)
            if m_u:
                cleaned = re.sub(r"<[^>]+>", "", html_lib.unescape(m_u.group(1))).strip()
                if cleaned and len(cleaned) < 80:
                    user_name = cleaned
                    break
        return sk, user_name

    def _verify_session(self) -> Optional[dict]:
        for path in ("/my/courses.php", "/my/"):
            try:
                resp = self._open(self.base_url + path, timeout=20)
                cur_url = resp.geturl()
                if "/login/" in cur_url.lower():
                    continue
                body = resp.read().decode("utf-8", "ignore")
                if "login/index.php" in body and 'name="logintoken"' in body and '"sesskey"' not in body:
                    continue
                sk, uname = self._extract_sesskey_and_user(body)
                if sk:
                    self.sesskey = sk
                    return {"id": sk, "name": uname or self.username or "Student"}
            except Exception:
                continue
        return None

    def login(self, username: str, password: str, log: Callable[[str], None] = lambda _: None) -> dict:
        username = username.strip()
        if not username or not password:
            raise ValueError("Username and password are required.")

        log(f"Connecting to Moodle ({self.base_url}) ...")
        resp = self._open(self.base_url + "/login/index.php")
        page = resp.read().decode("utf-8", "ignore")
        cur_url = resp.geturl()

        user = self._verify_session()
        if user:
            self.logged_in = True
            self.current_user = user
            self.username = username
            self.password = password
            return user

        # 1. Native Moodle login form
        if 'name="username"' in page and 'name="password"' in page and self._is_same_host(cur_url):
            m_f = re.search(
                r'<form[^>]*action=["\']([^"\']*login/index\.php[^"\']*)["\'][^>]*>(.*?)</form>',
                page,
                re.S | re.IGNORECASE,
            ) or re.search(r'<form[^>]*id=["\']login["\'][^>]*action=["\']([^"\']+)["\'][^>]*>(.*?)</form>', page, re.S | re.I)
            if m_f:
                act = urllib.parse.urljoin(cur_url, html_lib.unescape(m_f.group(1)))
                payload = _parse_form_inputs(m_f.group(2))
                payload["username"] = username
                payload["password"] = password
                log(f"Signing in to Moodle as {username} ...")
                r2 = self._open(act, data=urllib.parse.urlencode(payload).encode("utf-8"))
                page = r2.read().decode("utf-8", "ignore")
                cur_url = r2.geturl()

        # 2. SSO chain fallback (CAS / Shibboleth / ADFS / SAML)
        self._follow_sso_chain(page, cur_url, username, password, log=log)

        user = self._verify_session()
        if not user:
            raise RuntimeError(
                "Moodle sign-in did not complete. Check your credentials, or use 'Sign in via browser' if your school uses SSO/2FA."
            )

        self.logged_in = True
        self.current_user = user
        self.username = username
        self.password = password
        log(f"Signed in to Moodle as {user.get('name', username)}.")
        return user

    def get_courses(self, intake_year: int) -> List[CourseInfo]:
        courses: List[CourseInfo] = []
        seen: Set[str] = set()

        # 1. Primary: Moodle internal AJAX service (Moodle 3.6 - 5.x)
        if self.sesskey:
            try:
                ajax_url = (
                    f"{self.base_url}/lib/ajax/service.php?"
                    f"sesskey={urllib.parse.quote(self.sesskey)}"
                    "&info=core_course_get_enrolled_courses_by_timeline_classification"
                )
                req_body = json.dumps(
                    [
                        {
                            "index": 0,
                            "methodname": "core_course_get_enrolled_courses_by_timeline_classification",
                            "args": {
                                "offset": 0,
                                "limit": 200,
                                "classification": "all",
                                "sort": "fullname",
                            },
                        }
                    ]
                ).encode("utf-8")
                resp = self._open(ajax_url, data=req_body, headers={"Content-Type": "application/json"})
                arr = self._parse_json_response(resp.read())
                if isinstance(arr, list) and arr and not arr[0].get("error"):
                    raw_list = (arr[0].get("data") or {}).get("courses") or []
                    for c in raw_list:
                        cid = str(c.get("id") or "").strip()
                        if not cid or cid in seen:
                            continue
                        seen.add(cid)
                        raw_code = (c.get("shortname") or "").strip()
                        name = html_lib.unescape(c.get("fullname") or "").strip()
                        if not name:
                            continue
                        term_name = (c.get("coursecategory") or "").strip()
                        short_code = extract_course_code(raw_code, name)
                        sem_sort, sem_code, sem_detail = parse_semester_label(
                            term_name,
                            f"{raw_code} {name}",
                            intake_year,
                            start_date_hint=c.get("startdate"),
                        )
                        courses.append(
                            CourseInfo(
                                course_id=cid,
                                course_code=raw_code,
                                short_code=short_code,
                                name=name,
                                display_name=format_course_display_name(raw_code, name),
                                term_name=term_name,
                                semester_sort=sem_sort,
                                semester_code=sem_code,
                                semester_detail=sem_detail,
                                platform="moodle",
                                course_url=c.get("viewurl") or f"{self.base_url}/course/view.php?id={cid}",
                            )
                        )
            except Exception:
                pass

        # 2. Fallback: scrape /my/courses.php and /my/
        if not courses:
            for path in ("/my/courses.php", "/my/"):
                try:
                    body = self._open(self.base_url + path).read().decode("utf-8", "ignore")
                    for m in re.finditer(
                        r'href=["\']([^"\']*course/view\.php\?id=(\d+)[^"\']*)["\'][^>]*>(.*?)</a>',
                        body,
                        re.S | re.IGNORECASE,
                    ):
                        cid = m.group(2)
                        if cid in seen:
                            continue
                        label = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html_lib.unescape(m.group(3)))).strip()
                        if not label or len(label) < 3:
                            continue
                        seen.add(cid)
                        short_code = extract_course_code(label, label)
                        sem_sort, sem_code, sem_detail = parse_semester_label("", label, intake_year)
                        courses.append(
                            CourseInfo(
                                course_id=cid,
                                course_code=short_code,
                                short_code=short_code,
                                name=label,
                                display_name=format_course_display_name(short_code, label),
                                term_name="",
                                semester_sort=sem_sort,
                                semester_code=sem_code,
                                semester_detail=sem_detail,
                                platform="moodle",
                                course_url=f"{self.base_url}/course/view.php?id={cid}",
                            )
                        )
                except Exception:
                    continue

        courses.sort(key=lambda x: (x.semester_sort, x.short_code, x.display_name))
        return courses

    def discover_materials(
        self,
        course: CourseInfo,
        log: Callable[[str], None] = lambda _: None,
        cancel_event: Optional[threading.Event] = None,
    ) -> List[MaterialItem]:
        cid = course.course_id
        found: Dict[str, MaterialItem] = {}

        def cancelled() -> bool:
            return bool(cancel_event and cancel_event.is_set())

        def add_pluginfile(url: str, source: str, context: str, fallback_name: str = ""):
            clean_url = url.split("#")[0]
            # Strip ?forcedownload=1 for deduplication key
            key = clean_url.split("?")[0]
            if key in found:
                return
            fname = urllib.parse.unquote(Path(urllib.parse.urlparse(key).path).name)
            if not fname or "." not in fname:
                fname = fallback_name or "file"
            found[key] = MaterialItem(
                file_id=key,
                filename=sanitize_filename(fname),
                download_url=clean_url,
                source=source,
                context=context,
            )

        def scan_pluginfiles_in_html(html_text: str, source: str, context: str):
            cleaned = re.sub(r"<img\b[^>]*>", "", html_text or "", flags=re.IGNORECASE)
            for m in re.finditer(r'href=["\']([^"\']*pluginfile\.php[^"\']+)["\']', cleaned, re.IGNORECASE):
                u = urllib.parse.urljoin(self.base_url + "/", html_lib.unescape(m.group(1)))
                add_pluginfile(u, source, context)

        log(f"  Scanning Moodle course page for {course.short_code} ...")
        try:
            course_url = course.course_url or f"{self.base_url}/course/view.php?id={cid}"
            page = self._open(course_url, timeout=25).read().decode("utf-8", "ignore")
        except Exception:
            return []

        # Split page into sections to preserve topic/week/lecture context
        section_blocks = re.split(r'(?=<li[^>]*id=["\']section-\d+["\'])', page, flags=re.IGNORECASE)
        if len(section_blocks) <= 1:
            section_blocks = [page]

        seen_activities: Set[str] = set()
        for blk in section_blocks:
            if cancelled():
                return []
            sec_title = ""
            m_st = (
                re.search(r'data-sectionname=["\']([^"\']+)["\']', blk, re.I)
                or re.search(r'<h[234][^>]*class=["\'][^"\']*sectionname[^"\']*["\'][^>]*>(.*?)</h[234]>', blk, re.S | re.I)
            )
            if m_st:
                sec_title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html_lib.unescape(m_st.group(1)))).strip()

            # Direct pluginfile links embedded in section summaries
            scan_pluginfiles_in_html(blk, "module", sec_title)

            # Moodle activity links: resource, folder, assign, page
            for m_act in re.finditer(
                r'href=["\']([^"\']*/mod/(resource|folder|assign|page)/view\.php\?id=(\d+)[^"\']*)["\'][^>]*>(.*?)</a>',
                blk,
                re.S | re.IGNORECASE,
            ):
                if cancelled():
                    return []
                act_url = urllib.parse.urljoin(self.base_url + "/", html_lib.unescape(m_act.group(1)))
                act_type = m_act.group(2).lower()
                act_key = f"{act_type}:{m_act.group(3)}"
                if act_key in seen_activities:
                    continue
                seen_activities.add(act_key)
                act_title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html_lib.unescape(m_act.group(4)))).strip()
                ctx = f"{sec_title} / {act_title}" if (sec_title and act_title) else (act_title or sec_title)

                try:
                    if act_type == "resource":
                        # Moodle resource either redirects straight to pluginfile.php or renders an HTML wrapper
                        r_res = self._open(act_url, timeout=20)
                        final_u = r_res.geturl()
                        ct = (r_res.headers.get("Content-Type") or "").lower()
                        if "text/html" not in ct:
                            fname = _filename_from_headers_or_url(r_res.headers, final_u, fallback=act_title)
                            r_res.close()
                            add_pluginfile(final_u, "module", ctx, fallback_name=fname)
                        else:
                            res_html = r_res.read().decode("utf-8", "ignore")
                            scan_pluginfiles_in_html(res_html, "module", ctx)
                    elif act_type == "folder":
                        f_html = self._open(act_url, timeout=20).read().decode("utf-8", "ignore")
                        scan_pluginfiles_in_html(f_html, "folder", ctx)
                    elif act_type == "assign":
                        a_html = self._open(act_url, timeout=20).read().decode("utf-8", "ignore")
                        scan_pluginfiles_in_html(a_html, "assignment", ctx)
                    elif act_type == "page":
                        p_html = self._open(act_url, timeout=20).read().decode("utf-8", "ignore")
                        scan_pluginfiles_in_html(p_html, "page", ctx)
                except Exception:
                    continue

        return list(found.values())


# =============================================================================
# 4. D2L BRIGHTSPACE CLIENT (Valence LP / LE APIs)
# =============================================================================

class D2LClient(BaseLMSClient):
    platform = "d2l"
    platform_label = "D2L Brightspace"

    def __init__(self, base_url: str):
        super().__init__(base_url)
        self.lp_ver: str = "1.43"
        self.le_ver: str = "1.75"

    def _probe_versions(self) -> Optional[dict]:
        for lp in ("1.45", "1.43", "1.40", "1.35", "1.28", "1.20", "1.10", "1.0"):
            try:
                me = self.api_get(f"/d2l/api/lp/{lp}/users/whoami")
                if isinstance(me, dict) and me.get("Identifier"):
                    self.lp_ver = lp
                    # Also discover supported LE version
                    try:
                        vers = self.api_get("/d2l/api/versions/")
                        if isinstance(vers, list):
                            for entry in vers:
                                if entry.get("ProductCode") == "le" and entry.get("LatestVersion"):
                                    self.le_ver = str(entry["LatestVersion"])
                                elif entry.get("ProductCode") == "lp" and entry.get("LatestVersion"):
                                    self.lp_ver = str(entry["LatestVersion"])
                    except Exception:
                        pass
                    full_name = f"{me.get('FirstName', '')} {me.get('LastName', '')}".strip()
                    return {
                        "id": str(me["Identifier"]),
                        "name": full_name or me.get("UniqueName") or "Student",
                    }
            except Exception:
                continue
        return None

    def _verify_session(self) -> Optional[dict]:
        return self._probe_versions()

    def login(self, username: str, password: str, log: Callable[[str], None] = lambda _: None) -> dict:
        username = username.strip()
        if not username or not password:
            raise ValueError("Username and password are required.")

        log(f"Connecting to D2L Brightspace ({self.base_url}) ...")
        resp = self._open(self.base_url + "/d2l/login")
        page = resp.read().decode("utf-8", "ignore")
        cur_url = resp.geturl()

        user = self._verify_session()
        if user:
            self.logged_in = True
            self.current_user = user
            self.username = username
            self.password = password
            return user

        # 1. Native D2L login form
        if 'name="userName"' in page and 'name="password"' in page:
            m_f = re.search(
                r'<form[^>]*action=["\']([^"\']+)["\'][^>]*>(.*?)</form>',
                page,
                re.S | re.IGNORECASE,
            )
            if m_f:
                act = urllib.parse.urljoin(cur_url, html_lib.unescape(m_f.group(1)))
                payload = _parse_form_inputs(m_f.group(2))
                payload["userName"] = username
                payload["password"] = password
                payload.setdefault("d2l_referrer", "")
                log(f"Signing in to D2L Brightspace as {username} ...")
                r2 = self._open(act, data=urllib.parse.urlencode(payload).encode("utf-8"))
                page = r2.read().decode("utf-8", "ignore")
                cur_url = r2.geturl()

        # 2. SSO chain (ADFS / Shibboleth / CAS / SAML)
        self._follow_sso_chain(page, cur_url, username, password, log=log)

        user = self._verify_session()
        if not user:
            raise RuntimeError(
                "D2L Brightspace sign-in did not complete. Most Brightspace schools use Microsoft/Duo 2FA — please click 'Sign in via browser' below."
            )

        self.logged_in = True
        self.current_user = user
        self.username = username
        self.password = password
        log(f"Signed in to D2L Brightspace as {user.get('name', username)}.")
        return user

    def get_courses(self, intake_year: int) -> List[CourseInfo]:
        courses: List[CourseInfo] = []
        seen: Set[str] = set()
        bookmark = ""

        for _ in range(20):
            url = f"/d2l/api/lp/{self.lp_ver}/enrollments/myenrollments/?orgUnitTypeId=3"
            if bookmark:
                url += f"&bookmark={urllib.parse.quote(bookmark)}"
            try:
                data = self.api_get(url)
            except Exception:
                break
            items = data.get("Items") or []
            for entry in items:
                ou = entry.get("OrgUnit") or {}
                cid = str(ou.get("Id") or "").strip()
                if not cid or cid in seen:
                    continue
                seen.add(cid)
                name = (ou.get("Name") or "").strip()
                raw_code = (ou.get("Code") or "").strip()
                if not name:
                    continue
                access = entry.get("Access") or {}
                start_date = access.get("StartDate")
                short_code = extract_course_code(raw_code, name)
                sem_sort, sem_code, sem_detail = parse_semester_label(
                    "", f"{raw_code} {name}", intake_year, start_date_hint=start_date
                )
                courses.append(
                    CourseInfo(
                        course_id=cid,
                        course_code=raw_code,
                        short_code=short_code,
                        name=name,
                        display_name=format_course_display_name(raw_code, name),
                        term_name="",
                        semester_sort=sem_sort,
                        semester_code=sem_code,
                        semester_detail=sem_detail,
                        platform="d2l",
                        course_url=f"{self.base_url}/d2l/home/{cid}",
                    )
                )
            pinfo = data.get("PagingInfo") or {}
            if pinfo.get("HasMoreItems") and pinfo.get("Bookmark"):
                bookmark = str(pinfo["Bookmark"])
            else:
                break

        courses.sort(key=lambda x: (x.semester_sort, x.short_code, x.display_name))
        return courses

    def discover_materials(
        self,
        course: CourseInfo,
        log: Callable[[str], None] = lambda _: None,
        cancel_event: Optional[threading.Event] = None,
    ) -> List[MaterialItem]:
        cid = course.course_id
        found: Dict[str, MaterialItem] = {}

        def cancelled() -> bool:
            return bool(cancel_event and cancel_event.is_set())

        def add_item(key: str, fname: str, url: str, source: str, context: str, size: int = 0):
            if key in found or not url:
                return
            found[key] = MaterialItem(
                file_id=key,
                filename=sanitize_filename(fname),
                download_url=url,
                size=size,
                source=source,
                context=context,
            )

        # 1. Table of Contents API (/content/toc returns the full nested tree in one call!)
        log(f"  Scanning D2L Content TOC for {course.short_code} ...")
        try:
            toc = self.api_get(f"/d2l/api/le/{self.le_ver}/{cid}/content/toc")

            def walk_modules(modules: list, parent_ctx: str):
                for mod in modules or []:
                    if cancelled():
                        return
                    mtitle = (mod.get("Title") or "").strip()
                    ctx = f"{parent_ctx} / {mtitle}" if (parent_ctx and mtitle) else (mtitle or parent_ctx)

                    for topic in mod.get("Topics") or []:
                        if cancelled():
                            return
                        tid = str(topic.get("TopicId") or topic.get("Identifier") or "")
                        ttitle = (topic.get("Title") or "").strip()
                        turl = (topic.get("Url") or "").strip()
                        t_ctx = f"{ctx} / {ttitle}" if (ctx and ttitle) else (ttitle or ctx)
                        if not turl:
                            continue
                        full_url = urllib.parse.urljoin(self.base_url + "/", turl.lstrip("/"))
                        path_name = urllib.parse.unquote(Path(urllib.parse.urlparse(full_url).path).name)
                        ext = Path(path_name).suffix.lower()

                        if ext in (".html", ".htm") and "/content/enforced/" in full_url.lower():
                            # HTML topic page: scan inside for linked PDFs/slides/code
                            try:
                                body = self._open(full_url, timeout=20).read().decode("utf-8", "ignore")
                                cleaned = re.sub(r"<img\b[^>]*>", "", body, flags=re.I)
                                for m in re.finditer(r'href=["\']([^"\']+/content/enforced/[^"\']+)["\']', cleaned, re.I):
                                    sub_u = urllib.parse.urljoin(full_url, html_lib.unescape(m.group(1)))
                                    sub_name = urllib.parse.unquote(Path(urllib.parse.urlparse(sub_u).path).name)
                                    if sub_name and "." in sub_name:
                                        add_item(sub_u, sub_name, sub_u, "page", t_ctx)
                            except Exception:
                                pass
                        elif path_name and "." in path_name:
                            dl_url = (
                                f"{self.base_url}/d2l/le/content/{cid}/topics/files/download/{tid}/DirectFileTopicDownload"
                                if tid and topic.get("TypeIdentifier") == "File" and not turl.startswith("http")
                                else full_url
                            )
                            # Prefer direct /content/enforced/ URL when available since it works cleanly with cookies
                            if "/content/enforced/" in full_url.lower():
                                dl_url = full_url
                            add_item(f"topic:{tid or dl_url}", path_name, dl_url, "module", t_ctx)

                    walk_modules(mod.get("Modules") or [], ctx)

            walk_modules(toc.get("Modules") or [], "")
        except Exception:
            pass

        if cancelled():
            return []

        # 2. D2L Dropbox / Assignments API
        log(f"  Scanning D2L Assignments (Dropbox) for {course.short_code} ...")
        try:
            folders = self.api_get(f"/d2l/api/le/{self.le_ver}/{cid}/dropbox/folders/")
            if isinstance(folders, list):
                for fl in folders:
                    if cancelled():
                        return []
                    fid = str(fl.get("Id") or "")
                    fname_ctx = (fl.get("Name") or "").strip()
                    for att in fl.get("Attachments") or []:
                        att_id = str(att.get("FileId") or "")
                        att_name = att.get("FileName") or f"assignment_{att_id}"
                        att_url = f"{self.base_url}/d2l/api/le/{self.le_ver}/{cid}/dropbox/folders/{fid}/attachments/{att_id}"
                        add_item(f"dropbox:{fid}:{att_id}", att_name, att_url, "assignment", fname_ctx, size=int(att.get("Size") or 0))
                    instr_html = ((fl.get("CustomInstructions") or {}).get("Html") or "")
                    for m in re.finditer(r'href=["\']([^"\']+/content/enforced/[^"\']+)["\']', instr_html, re.I):
                        sub_u = urllib.parse.urljoin(self.base_url + "/", html_lib.unescape(m.group(1)).lstrip("/"))
                        sub_name = urllib.parse.unquote(Path(urllib.parse.urlparse(sub_u).path).name)
                        if sub_name and "." in sub_name:
                            add_item(sub_u, sub_name, sub_u, "assignment", fname_ctx)
        except Exception:
            pass

        return list(found.values())


def create_lms_client(platform: str, base_url: str) -> BaseLMSClient:
    """Instantiate the matching LMS client (auto-detecting if platform == 'auto')."""
    p = (platform or "auto").strip().lower()
    if p == "auto" or p not in ("canvas", "blackboard", "moodle", "d2l"):
        p = detect_platform(base_url)
    mapping = {
        "canvas": CanvasClient,
        "blackboard": BlackboardClient,
        "moodle": MoodleClient,
        "d2l": D2LClient,
    }
    return mapping[p](base_url)


# =============================================================================
# ZERO-DEPENDENCY PURE-PYTHON CDP BROWSER SIGN-IN (FOR 2FA / MICROSOFT / DUO)
# =============================================================================

def _find_chromium_browser() -> Optional[Path]:
    candidates = [
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
        Path(os.environ.get("LOCALAPPDATA", "")) / r"Google\Chrome\Application\chrome.exe",
    ]
    for exe in ("msedge", "chrome"):
        found = shutil.which(exe)
        if found:
            candidates.append(Path(found))
    return next((p for p in candidates if p.is_file()), None)


def _cdp_ws_command(ws_url: str, method: str, params: Optional[dict] = None, timeout: float = 8.0) -> dict:
    """Minimal pure-Python RFC 6455 WebSocket client for localhost Chrome DevTools Protocol."""
    parsed = urllib.parse.urlparse(ws_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 80
    path = parsed.path + (f"?{parsed.query}" if parsed.query else "")

    sock = socket.create_connection((host, port), timeout=timeout)
    try:
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        handshake = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(handshake.encode("ascii"))

        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                raise RuntimeError("CDP WebSocket closed during handshake.")
            buf += chunk
        header_end = buf.index(b"\r\n\r\n") + 4
        leftover = buf[header_end:]

        # Send masked client text frame
        payload = json.dumps({"id": 1, "method": method, "params": params or {}}).encode("utf-8")
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        n = len(payload)
        if n < 126:
            hdr = struct.pack("!BB", 0x81, 0x80 | n)
        elif n < 65536:
            hdr = struct.pack("!BBH", 0x81, 0x80 | 126, n)
        else:
            hdr = struct.pack("!BBQ", 0x81, 0x80 | 127, n)
        sock.sendall(hdr + mask + masked)

        # Read frames until id == 1 response arrives
        def read_exact(count: int) -> bytes:
            nonlocal leftover
            while len(leftover) < count:
                chunk = sock.recv(65536)
                if not chunk:
                    raise RuntimeError("CDP WebSocket closed unexpectedly.")
                leftover += chunk
            out, leftover = leftover[:count], leftover[count:]
            return out

        deadline = time.time() + timeout
        while time.time() < deadline:
            b1, b2 = read_exact(2)
            opcode = b1 & 0x0F
            is_masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", read_exact(8))[0]
            frame_mask = read_exact(4) if is_masked else None
            data = read_exact(length)
            if frame_mask:
                data = bytes(b ^ frame_mask[i % 4] for i, b in enumerate(data))
            if opcode == 0x8:
                break
            if opcode in (0x1, 0x2):
                msg = json.loads(data.decode("utf-8", "ignore"))
                if msg.get("id") == 1:
                    return msg.get("result") or {}
        return {}
    finally:
        try:
            sock.close()
        except Exception:
            pass


def browser_sso_login(
    base_url: str,
    platform: str = "auto",
    timeout_seconds: int = 240,
    log: Callable[[str], None] = lambda _: None,
    cancel_event: Optional[threading.Event] = None,
) -> Tuple[BaseLMSClient, dict]:
    """
    Launch a clean Edge/Chrome window so the user can complete any school SSO/2FA
    (Microsoft Entra, Duo, Okta, Shibboleth, CAS) for Canvas, Blackboard, Moodle, or D2L.
    Once authenticated, automatically extracts cookies via local CDP and closes the login window.
    """
    browser = _find_chromium_browser()
    if not browser:
        raise RuntimeError("Microsoft Edge or Google Chrome is required for browser sign-in.")

    # Allocate a free localhost port for DevTools
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        cdp_port = s.getsockname()[1]

    client = create_lms_client(platform, base_url)
    target_host = client.host
    tmp_profile = tempfile.mkdtemp(prefix="lms_sso_login_")

    cmd = [
        str(browser),
        f"--remote-debugging-port={cdp_port}",
        f"--user-data-dir={tmp_profile}",
        "--window-size=980,740",
        "--no-first-run",
        "--no-default-browser-check",
        client.base_url + "/",
    ]
    log(f"Opening {browser.stem} for {client.platform_label} sign-in ...")
    proc = subprocess.Popen(cmd)

    try:
        deadline = time.time() + timeout_seconds
        last_check = 0.0
        while time.time() < deadline:
            if cancel_event and cancel_event.is_set():
                raise DownloadCancelledError("Browser sign-in cancelled.")
            if proc.poll() is not None:
                raise RuntimeError("Login browser window was closed before sign-in finished.")

            time.sleep(1.0)
            if time.time() - last_check < 1.5:
                continue
            last_check = time.time()

            try:
                tabs_raw = urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json", timeout=3).read()
                tabs = json.loads(tabs_raw.decode("utf-8", "ignore"))
            except Exception:
                continue

            page_tabs = [t for t in tabs if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
            if not page_tabs:
                continue

            # Check whether any tab is back on the LMS host and past the login screen
            on_lms = False
            ws_url = page_tabs[0]["webSocketDebuggerUrl"]
            for t in page_tabs:
                tu = (t.get("url") or "").lower()
                if target_host in urllib.parse.urlparse(tu).netloc.lower():
                    ws_url = t["webSocketDebuggerUrl"]
                    if not any(kw in tu for kw in ("/login", "auth-saml", "adfs", "idp.", "microsoftonline", "duosecurity")):
                        on_lms = True
                        break
            if not on_lms:
                continue

            # Pull cookies via CDP and test LMS session
            try:
                res = _cdp_ws_command(ws_url, "Network.getAllCookies")
                cookies = res.get("cookies") or []
                if not cookies:
                    continue
                # If platform was auto, re-check with final URL if needed
                test_client = create_lms_client(client.platform, client.base_url)
                test_client.import_cookies(cookies)
                user = test_client._verify_session()
                if user:
                    test_client.logged_in = True
                    test_client.current_user = user
                    log(f"Browser sign-in verified for {test_client.platform_label} ({user.get('name', 'Student')}).")
                    return test_client, user
            except Exception:
                continue

        raise RuntimeError("Browser sign-in timed out. Please try again.")
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=4)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        shutil.rmtree(tmp_profile, ignore_errors=True)
