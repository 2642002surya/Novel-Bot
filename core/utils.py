from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
from dataclasses import dataclass
from typing import Any, List, Optional, Set, Tuple
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

URL_REGEX = re.compile(
    r"https?://(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,}(?:/[^\s<>\"'\)\]]*)?",
    re.IGNORECASE,
)

IGNORED_DOMAINS = {
    "discord.com",
    "discordapp.com",
    "cdn.discordapp.com",
    "media.discordapp.net",
    "tenor.com",
    "giphy.com",
    "youtube.com",
    "youtu.be",
    "twitter.com",
    "x.com",
    "tiktok.com",
    "imgur.com",
    "i.imgur.com",
    "reddit.com",
    "google.com",
}

IGNORED_EXTENSIONS = (
    ".webp",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".mp4",
    ".webm",
    ".mov",
    ".mp3",
    ".wav",
)

DEFAULT_IGNORED_KEYWORDS = {
    "discord.gg",
    "discord.com/invite",
    "patreon.com",
    "ko-fi.com",
    "buymeacoffee.com",
    "paypal.me",
    "fandom.com",
    "wikipedia.org",
    "carrd.co",
    "linktr.ee",
    "pornhub",
}

TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "ref",
    "fbclid",
    "gclid",
    "share",
}

# Matches trailing chapter segments like /chapter-456, /chapter-379-millions-of-orcs, /ch-12, /c12
CHAPTER_SEGMENT_PATTERNS = [
    re.compile(r"/chapter[-_/]?\d+(?:[-_a-zA-Z0-9.]*)?/?$", re.IGNORECASE),
    re.compile(r"/ch[-_/]?\d+(?:[-_a-zA-Z0-9.]*)?/?$", re.IGNORECASE),
    re.compile(r"/c\d+(?:[-_.]\d+)?/?$", re.IGNORECASE),
    re.compile(r"/episode[-_/]?\d+(?:[-_a-zA-Z0-9.]*)?/?$", re.IGNORECASE),
    re.compile(r"/vol(?:ume)?[-_/]?\d+/?$", re.IGNORECASE),
]

CHAPTER_NUMBER_EXTRACT = re.compile(
    r"(?:chapter|ch|episode|ep)[-_/.\s]*(\d+)",
    re.IGNORECASE,
)

STOPWORDS = {
    "the",
    "a",
    "an",
    "of",
    "in",
    "on",
    "to",
    "and",
    "novel",
    "webnovel",
    "book",
    "arts",
    "reborn",
    "chapter",
    "raw",
    "scan",
    "lightnovel",
    "translation",
    "tl",
    "official",
    "eng",
    "ch",
}

PROTECTED_CATEGORY_KEYWORDS = {
    "completed",
    "long novels",
    "favorites",
    "mature-library",
    "completed-library",
}


@dataclass(frozen=True)
class ParsedNovelURL:
    raw_url: str
    canonical_url: str
    domain: str
    extracted_slug: str
    inferred_title: str
    detected_chapter: Optional[int]


def is_safe_public_http_url(url: str) -> Tuple[bool, str]:
    """
    Validate that an outbound URL uses http/https and does not target loopback,
    private RFC1918, link-local, or reserved internal hosts (SSRF protection).
    """
    try:
        parsed = urlparse(url.strip())
    except Exception:
        return False, "Malformed URL"

    if parsed.scheme not in ("http", "https"):
        return False, "URL scheme must be http or https"

    host = (parsed.hostname or "").strip().lower()
    if not host or "." not in host:
        return False, "Invalid hostname"

    if host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"} or host.endswith((".local", ".internal", ".localhost")):
        return False, "Local/internal hostnames are blocked"

    try:
        ip_obj = ipaddress.ip_address(host)
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            return False, "Private or reserved IP ranges are blocked"
    except ValueError:
        # Host is a standard domain name, not a literal IP address
        pass

    return True, "OK"


def get_ignored_url_keywords() -> Set[str]:
    env_raw = os.getenv("IGNORED_URL_KEYWORDS", "")
    custom = {w.strip().lower() for w in env_raw.split(",") if w.strip()}
    return DEFAULT_IGNORED_KEYWORDS | custom


def get_target_novel_domains() -> Set[str]:
    raw = os.getenv("TARGET_NOVEL_DOMAINS", "").strip()
    if not raw:
        return set()
    return {d.strip().lower() for d in raw.split(",") if d.strip()}


def is_allowed_novel_domain(domain: str) -> bool:
    allowed = get_target_novel_domains()
    if not allowed:
        return True
    dom_lower = domain.lower()
    return any(target in dom_lower for target in allowed)


def is_protected_discord_channel(channel: Any) -> bool:
    cat = getattr(channel, "category", None)
    if not cat or not getattr(cat, "name", None):
        return False
    cat_lower = cat.name.lower()
    return any(kw in cat_lower for kw in PROTECTED_CATEGORY_KEYWORDS)


def extract_urls(text: str) -> List[str]:
    if not text:
        return []
    matches = URL_REGEX.findall(text)
    cleaned: List[str] = []
    seen = set()
    for raw in matches:
        url = raw.rstrip(".,;:!?)]}>\"'")
        if url and url not in seen:
            seen.add(url)
            cleaned.append(url)
    return cleaned


def is_valid_novel_url(url: str) -> bool:
    try:
        is_safe, _ = is_safe_public_http_url(url)
        if not is_safe:
            return False

        raw_lower = url.strip().lower()
        for kw in get_ignored_url_keywords():
            if kw in raw_lower:
                return False

        parsed = urlparse(url.strip())
        host = (parsed.hostname or "").lower()
        bare_host = host[4:] if host.startswith("www.") else host
        if bare_host in IGNORED_DOMAINS or host in IGNORED_DOMAINS:
            return False

        clean_path = parsed.path.lower().split("?")[0]
        if clean_path.endswith(IGNORED_EXTENSIONS):
            return False

        path = parsed.path.strip("/")
        if not path:
            return False
        return True
    except Exception:
        return False


def slugify(text: str, max_length: int = 100) -> str:
    """Convert arbitrary text into a clean lowercase hyphenated slug."""
    if not text:
        return "untitled-novel"
    value = text.lower().strip()
    value = re.sub(r"['’]", "", value)
    value = re.sub(r"[^a-z0-9]+", "-", value)
    value = re.sub(r"-{2,}", "-", value).strip("-")
    if not value:
        return "untitled-novel"
    return value[:max_length].rstrip("-")


def normalize_title(title: str) -> str:
    if not title:
        return ""
    text = title.lower().strip()
    text = re.sub(r"\[[^\]]*\]|\([^\)]*\)", " ", text)
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    tokens = [tok for tok in text.split() if tok not in STOPWORDS]
    return " ".join(tokens).strip()


def are_slugs_matching(slug_a: str, slug_b: str) -> bool:
    if not slug_a or not slug_b:
        return False
    clean_a = slugify(slug_a)
    clean_b = slugify(slug_b)
    if clean_a == clean_b:
        return True

    nums_a = set(re.findall(r"\b\d+\b", clean_a))
    nums_b = set(re.findall(r"\b\d+\b", clean_b))
    if nums_a != nums_b:
        return False

    tok_a = {t for t in clean_a.split("-") if t and t not in STOPWORDS}
    tok_b = {t for t in clean_b.split("-") if t and t not in STOPWORDS}
    if not tok_a or not tok_b:
        return False
    if tok_a == tok_b:
        return True
    return (len(tok_a & tok_b) / len(tok_a | tok_b)) >= 0.85


def is_channel_named_after_novel(channel_name: str, slug: str) -> bool:
    ch_tokens = {t for t in slugify(channel_name).split("-") if t and t not in STOPWORDS}
    slug_tokens = {t for t in slugify(slug).split("-") if t and t not in STOPWORDS}
    if not ch_tokens or not slug_tokens:
        return False
    common = ch_tokens & slug_tokens
    return len(common) >= 2 or common == ch_tokens or common == slug_tokens


def slug_to_title(slug: str) -> str:
    cleaned = re.sub(r"^\d+[-_]", "", slug.strip("-_/"))
    cleaned = re.sub(r"[-_]+", " ", cleaned).strip()
    if not cleaned:
        return "Untitled Novel"
    words = cleaned.split()
    minor = {"of", "the", "and", "in", "on", "to", "a", "an", "for", "with"}
    formatted: List[str] = []
    for idx, word in enumerate(words):
        if idx > 0 and word.lower() in minor:
            formatted.append(word.lower())
        else:
            formatted.append(word.capitalize())
    return " ".join(formatted)


def derive_book_overview_url(url: str) -> str:
    """
    Given either a book page (/book/my-novel) or a chapter page (/book/my-novel/chapter-456-title),
    strip the trailing chapter segment so metadata scrapers can fetch the main book Description page.
    """
    parsed = urlparse(url.strip())
    path = parsed.path
    for pattern in CHAPTER_SEGMENT_PATTERNS:
        path = pattern.sub("", path)
    path = re.sub(r"/{2,}", "/", path).rstrip("/")
    if not path:
        path = parsed.path.rstrip("/")
    return urlunparse((parsed.scheme or "https", parsed.netloc, path, "", "", ""))


def format_display_path(url: str) -> str:
    parsed = canonicalize_novel_url(url)
    if not parsed:
        return url[:72] + "..." if len(url) > 75 else url
    ch_part = f"/ch-{parsed.detected_chapter}" if parsed.detected_chapter else ""
    display_str = f"{parsed.extracted_slug}{ch_part}"
    return display_str[:72] + "..." if len(display_str) > 75 else display_str


def canonicalize_novel_url(raw_url: str) -> Optional[ParsedNovelURL]:
    if not is_valid_novel_url(raw_url):
        return None

    parsed = urlparse(raw_url.strip())
    domain = (parsed.hostname or "").lower()
    if domain.startswith("www."):
        domain = domain[4:]

    detected_chapter: Optional[int] = None
    chap_match = CHAPTER_NUMBER_EXTRACT.search(parsed.path)
    if chap_match:
        try:
            detected_chapter = int(chap_match.group(1))
        except ValueError:
            detected_chapter = None

    path = parsed.path
    for pattern in CHAPTER_SEGMENT_PATTERNS:
        path = pattern.sub("", path)

    path = re.sub(r"/{2,}", "/", path).rstrip("/")
    if not path:
        path = parsed.path.rstrip("/")

    filtered_query = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in TRACKING_PARAMS
    ]
    query_str = urlencode(sorted(filtered_query))

    canonical_url = urlunparse(("https", domain, path, "", query_str, ""))

    segments = [seg for seg in path.split("/") if seg]
    candidate_seg = ""
    for seg in reversed(segments):
        if seg.lower() not in {
            "novel",
            "novels",
            "book",
            "books",
            "series",
            "read",
            "b",
            "n",
            "manga",
            "vip",
            "fiction",
            "stories",
            "index.php",
            "archives",
            "novel-book",
            "lightnovel",
            "webnovel",
            "novel-list",
        }:
            if not seg.isdigit():
                candidate_seg = re.sub(r"\.(html|php|htm|aspx)$", "", seg, flags=re.IGNORECASE)
                break
    if not candidate_seg and segments:
        candidate_seg = re.sub(r"\.(html|php|htm|aspx)$", "", segments[-1], flags=re.IGNORECASE)

    candidate_seg = re.sub(r"[-_]\d{4,}$", "", candidate_seg)
    extracted_slug = slugify(candidate_seg, max_length=100)
    inferred_title = slug_to_title(extracted_slug)

    return ParsedNovelURL(
        raw_url=raw_url.strip(),
        canonical_url=canonical_url,
        domain=domain,
        extracted_slug=extracted_slug,
        inferred_title=inferred_title,
        detected_chapter=detected_chapter,
    )


def compute_payload_hash(payload: Any) -> str:
    serialized = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def safe_channel_slug(title: str, prefix: str = "", max_len: int = 100) -> str:
    """Build a Discord-compliant channel name using the clean novel slug (no 'series-' prefix)."""
    clean_prefix = prefix.strip("-")
    if clean_prefix:
        base = slugify(title, max_length=max_len - len(clean_prefix) - 1)
        return f"{clean_prefix}-{base}"[:100].rstrip("-")
    return slugify(title, max_length=100)