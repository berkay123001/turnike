"""pages/index.html: CSP meta tag (script hash, no inline handlers), visible format characters in esc(),
and a guard for non-array grounds (security review 2026-10-15, L7 and L2)."""
from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAGE = (ROOT / "pages" / "index.html").read_text(encoding="utf-8")


def _csp() -> str:
    match = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]*)">', PAGE)
    assert match, "CSP meta tag missing"
    return match.group(1)


def test_csp_allows_exactly_the_one_inline_script() -> None:
    scripts = re.findall(r"<script>(.*?)</script>", PAGE, re.S)
    assert len(scripts) == 1
    digest = base64.b64encode(hashlib.sha256(scripts[0].encode("utf-8")).digest()).decode()
    csp = _csp()
    assert f"script-src 'sha256-{digest}'" in csp, "inline script changed: refresh the CSP hash"
    assert "'unsafe-inline'" not in csp.split("script-src", 1)[1].split(";", 1)[0]
    for directive in ("default-src 'none'", "connect-src 'self'", "object-src 'none'", "base-uri 'none'"):
        assert directive in csp
    assert PAGE.index("Content-Security-Policy") < PAGE.index("<script")


def test_page_has_no_inline_event_handlers_or_javascript_urls() -> None:
    assert not re.search(r"\son[a-z]+\s*=\s*[\"']", PAGE)
    assert "javascript:" not in PAGE


def test_esc_shows_format_characters_and_grounds_are_guarded() -> None:
    assert ".replace(/\\p{Cf}/gu, cfVisible)" in PAGE and "\\u27e8U+" in PAGE
    assert "Array.isArray(d.grounds) ? d.grounds : []" in PAGE
    assert "(d.grounds || [])" not in PAGE


JUDGES = (ROOT / "pages" / "judges.html").read_text(encoding="utf-8")


def test_judges_page_is_static_under_a_strict_csp() -> None:
    match = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]*)">', JUDGES)
    assert match, "CSP meta tag missing"
    csp = match.group(1)
    for directive in ("default-src 'none'", "base-uri 'none'", "form-action 'none'", "object-src 'none'"):
        assert directive in csp
    assert "script-src" not in csp, "the judges page runs no script; default-src 'none' must cover it"
    assert "<script" not in JUDGES
    assert not re.search(r"\son[a-z]+\s*=\s*[\"']", JUDGES)
    assert "javascript:" not in JUDGES


def test_judges_page_links_only_to_known_hosts() -> None:
    hosts = {re.match(r"https://([^/]+)", h).group(1) for h in re.findall(r'href="(https://[^"]+)"', JUDGES)}
    assert hosts <= {"gitlab.com", "github.com", "berkay123001.github.io", "www.youtube.com", "youtu.be",
                     "www.legitsecurity.com", "huggingface.co", "fonts.googleapis.com", "fonts.gstatic.com"}
