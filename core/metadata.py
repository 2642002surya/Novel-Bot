from __future__ import annotations

import asyncio
import datetime
import json
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

import aiohttp
from bs4 import BeautifulSoup, Tag

from core.models import GENRE_LIST, OriginLanguage, THEME_LIST
from core.utils import derive_book_overview_url, is_safe_public_http_url

logger = logging.getLogger("celestial.metadata")

CHAPTER_COUNT_PATTERNS = [
    re.compile(r"(\d{1,5})\s*(?:chapters|chaps|episodes)", re.IGNORECASE),
    re.compile(r"chapter\s*(\d{1,5})", re.IGNORECASE),
]

DESCRIPTION_SYNONYMS = (
    "description",
    "synopsis",
    "summary",
    "about",
    "storyline",
    "blurb",
    "introduction",
    "plot",
    "overview",
)

BOILERPLATE_DESC_PATTERN = re.compile(
    r"^\s*(?:read\s+chapter\s+\d+|read\s+latest\s+chapters?|chapter\s+\d+\s*[:\-])",
    re.IGNORECASE,
)


@dataclass
class ScrapedMetadata:
    title: Optional[str] = None
    author: Optional[str] = None
    synopsis: Optional[str] = None
    cover_url: Optional[str] = None
    origin_language: str = OriginLanguage.UNKNOWN.value
    latest_chapter: int = 0
    latest_chapter_url: Optional[str] = None
    genres: List[str] = field(default_factory=list)
    themes: List[str] = field(default_factory=list)
    aliases: List[str] = field(default_factory=list)
    http_status: int = 200
    success: bool = False
    source_url: Optional[str] = None
    fetched_at: Optional[str] = None
    failure_reason: Optional[str] = None
    extracted_fields: List[str] = field(default_factory=list)


class MetadataFetcher:
    """
    Async HTTP metadata & chapter scraper with per-domain rate limiting,
    book-level overview resolution (so chapter URLs still pull full series descriptions),
    synonym-aware Description/Synopsis extraction, and latest chapter URL detection.
    """

    USER_AGENT = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )

    def __init__(self) -> None:
        max_concurrent = int(os.getenv("MAX_CONCURRENT_SCRAPES", "3"))
        self.delay_sec = float(os.getenv("DOMAIN_SCRAPE_DELAY_SEC", "1.5"))
        self._global_sem = asyncio.Semaphore(max_concurrent)
        self._domain_locks: Dict[str, asyncio.Lock] = {}
        self._last_request_ts: Dict[str, float] = {}
        self._session: Optional[aiohttp.ClientSession] = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=18, connect=8)
            self._session = aiohttp.ClientSession(
                timeout=timeout,
                headers={"User-Agent": self.USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
            )
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None

    def _get_domain_lock(self, domain: str) -> asyncio.Lock:
        if domain not in self._domain_locks:
            self._domain_locks[domain] = asyncio.Lock()
        return self._domain_locks[domain]

    async def fetch(self, url: str) -> ScrapedMetadata:
        """
        Fetch metadata for a novel URL. If `url` points to an individual chapter page
        (e.g., /book/slug/chapter-456), fetch the parent book overview page first for
        the full series Description/Author/Cover, and also inspect the chapter page if needed.
        """
        is_safe, reason = is_safe_public_http_url(url)
        if not is_safe:
            return ScrapedMetadata(
                http_status=400,
                success=False,
                source_url=url,
                failure_reason=reason,
            )

        book_url = derive_book_overview_url(url)
        book_meta = await self._fetch_single_url(book_url)

        if book_url.rstrip("/") == url.rstrip("/"):
            return book_meta

        chap_meta = await self._fetch_single_url(url)
        if not book_meta.success:
            return chap_meta

        if chap_meta.latest_chapter > book_meta.latest_chapter:
            book_meta.latest_chapter = chap_meta.latest_chapter
            book_meta.latest_chapter_url = chap_meta.latest_chapter_url or url
        elif not book_meta.latest_chapter_url:
            book_meta.latest_chapter_url = chap_meta.latest_chapter_url or url

        if not book_meta.synopsis and chap_meta.synopsis:
            book_meta.synopsis = chap_meta.synopsis
        if not book_meta.cover_url and chap_meta.cover_url:
            book_meta.cover_url = chap_meta.cover_url
        if not book_meta.author and chap_meta.author:
            book_meta.author = chap_meta.author

        book_meta.extracted_fields = self._collect_extracted_fields(book_meta)
        return book_meta

    async def _fetch_single_url(self, url: str) -> ScrapedMetadata:
        parsed = urlparse(url)
        domain = (parsed.hostname or "unknown").lower()
        lock = self._get_domain_lock(domain)

        async with self._global_sem:
            async with lock:
                loop = asyncio.get_running_loop()
                now = loop.time()
                last_ts = self._last_request_ts.get(domain, 0.0)
                wait_for = self.delay_sec - (now - last_ts)
                if wait_for > 0:
                    await asyncio.sleep(wait_for)

                result = await self._request_and_parse(url)
                self._last_request_ts[domain] = loop.time()
                return result

    async def _request_and_parse(self, url: str) -> ScrapedMetadata:
        session = await self._get_session()
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        try:
            async with session.get(url, allow_redirects=True) as resp:
                status = resp.status
                final_url = str(resp.url)
                if status == 429:
                    retry_after = resp.headers.get("Retry-After", "3")
                    try:
                        await asyncio.sleep(min(float(retry_after), 10.0))
                    except ValueError:
                        await asyncio.sleep(3.0)
                    return ScrapedMetadata(
                        http_status=429,
                        success=False,
                        source_url=final_url,
                        fetched_at=now_iso,
                        failure_reason="Rate limited (HTTP 429)",
                    )

                if status >= 400:
                    return ScrapedMetadata(
                        http_status=status,
                        success=False,
                        source_url=final_url,
                        fetched_at=now_iso,
                        failure_reason=f"HTTP {status}",
                    )

                content_type = resp.headers.get("Content-Type", "")
                if "text/html" not in content_type and "application/xhtml" not in content_type:
                    return ScrapedMetadata(
                        http_status=status,
                        success=False,
                        source_url=final_url,
                        fetched_at=now_iso,
                        failure_reason=f"Unsupported content-type ({content_type[:40]})",
                    )

                html = await resp.text(errors="replace")
                parsed = self._parse_html(html, status, final_url)
                parsed.fetched_at = now_iso
                return parsed
        except asyncio.TimeoutError:
            logger.warning("Metadata fetch timed out for %s", url)
            return ScrapedMetadata(
                http_status=408,
                success=False,
                source_url=url,
                fetched_at=now_iso,
                failure_reason="Request timeout",
            )
        except Exception as exc:
            logger.debug("Metadata fetch failed for %s: %s", url, exc)
            return ScrapedMetadata(
                http_status=500,
                success=False,
                source_url=url,
                fetched_at=now_iso,
                failure_reason=type(exc).__name__,
            )

    @staticmethod
    def _collect_extracted_fields(meta: ScrapedMetadata) -> List[str]:
        fields: List[str] = []
        if meta.title:
            fields.append("title")
        if meta.author:
            fields.append("author")
        if meta.synopsis:
            fields.append("synopsis")
        if meta.cover_url:
            fields.append("cover_url")
        if meta.latest_chapter > 0:
            fields.append("latest_chapter")
        if meta.genres:
            fields.append("genres")
        if meta.themes:
            fields.append("themes")
        return fields

    @staticmethod
    def _clean_description_text(raw: str) -> str:
        lines = [line.strip() for line in raw.splitlines() if line.strip()]
        cleaned = "\n\n".join(lines)
        cleaned = re.sub(r"[ \t]+", " ", cleaned).strip()
        return cleaned[:2200]

    def _extract_synonym_description(self, soup: BeautifulSoup) -> Optional[str]:
        candidates: List[str] = []

        for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
            try:
                data = json.loads(script.string or "")
                items = data if isinstance(data, list) else [data]
                for item in items:
                    if isinstance(item, dict) and isinstance(item.get("description"), str):
                        txt = self._clean_description_text(item["description"])
                        if len(txt) >= 40 and not BOILERPLATE_DESC_PATTERN.search(txt):
                            candidates.append(txt)
            except Exception:
                continue

        syn_regex = re.compile(
            r"(?:description|synopsis|summary|storyline|blurb|novel-intro|book-intro|about-novel|tab-desc)",
            re.IGNORECASE,
        )
        for el in soup.find_all(["div", "section", "article", "p"], attrs={"id": syn_regex}):
            if isinstance(el, Tag):
                txt = self._clean_description_text(el.get_text("\n", strip=True))
                if len(txt) >= 45 and not BOILERPLATE_DESC_PATTERN.search(txt):
                    candidates.append(txt)

        for el in soup.find_all(["div", "section", "article"], attrs={"class": syn_regex}):
            if isinstance(el, Tag):
                txt = self._clean_description_text(el.get_text("\n", strip=True))
                if 45 <= len(txt) <= 3500 and not BOILERPLATE_DESC_PATTERN.search(txt):
                    candidates.append(txt)

        heading_pattern = re.compile(
            r"^\s*(?:" + "|".join(DESCRIPTION_SYNONYMS) + r")\s*:?\s*$",
            re.IGNORECASE,
        )
        for tag in soup.find_all(["h1", "h2", "h3", "h4", "button", "a", "span", "div", "dt"]):
            if not isinstance(tag, Tag):
                continue
            label = tag.get_text(" ", strip=True)
            if heading_pattern.match(label):
                sib = tag.find_next_sibling(["div", "p", "section", "dd"])
                if sib:
                    txt = self._clean_description_text(sib.get_text("\n", strip=True))
                    if len(txt) >= 45 and not BOILERPLATE_DESC_PATTERN.search(txt):
                        candidates.append(txt)
                elif tag.parent:
                    parent_sib = tag.parent.find_next_sibling(["div", "p", "section"])
                    if parent_sib:
                        txt = self._clean_description_text(parent_sib.get_text("\n", strip=True))
                        if len(txt) >= 45 and not BOILERPLATE_DESC_PATTERN.search(txt):
                            candidates.append(txt)

        for meta_tag in (
            soup.find("meta", property="og:description"),
            soup.find("meta", attrs={"name": "description"}),
        ):
            if meta_tag and meta_tag.get("content"):
                txt = self._clean_description_text(str(meta_tag["content"]))
                if txt:
                    candidates.append(txt)

        if not candidates:
            return None

        non_boilerplate = [c for c in candidates if not BOILERPLATE_DESC_PATTERN.search(c)]
        pool = non_boilerplate if non_boilerplate else candidates
        pool.sort(key=lambda s: len(s), reverse=True)
        return pool[0][:2200]

    def _extract_latest_chapter_and_url(
        self, soup: BeautifulSoup, page_url: str, page_text_lower: str
    ) -> Tuple[int, Optional[str]]:
        best_num = 0
        best_url: Optional[str] = None

        chap_link_re = re.compile(r"(?:chapter|ch|episode|ep)[-_/.\s]*(\d{1,5})", re.IGNORECASE)
        for a in soup.find_all("a", href=True):
            href = str(a["href"]).strip()
            text = a.get_text(" ", strip=True)
            combined = f"{text} {href}"
            m = chap_link_re.search(combined)
            if m:
                try:
                    num = int(m.group(1))
                    if 0 < num < 20000 and num >= best_num:
                        best_num = num
                        best_url = urljoin(page_url, href)
                except ValueError:
                    continue

        for pat in CHAPTER_COUNT_PATTERNS:
            for match in pat.findall(page_text_lower):
                try:
                    num = int(match)
                    if 0 < num < 20000 and num > best_num:
                        best_num = num
                except ValueError:
                    continue

        return best_num, best_url

    def _parse_html(self, html: str, status: int, page_url: str) -> ScrapedMetadata:
        soup = BeautifulSoup(html, "html.parser")

        title: Optional[str] = None
        h1 = soup.find("h1")
        if h1:
            h1_txt = h1.get_text(" ", strip=True)
            if h1_txt and not re.match(r"^chapter\s+\d+", h1_txt, re.IGNORECASE):
                title = h1_txt
        if not title:
            og_title = soup.find("meta", property="og:title")
            if og_title and og_title.get("content"):
                title = str(og_title["content"]).strip()
        if not title and soup.title:
            title = soup.title.get_text(" ", strip=True)

        if title:
            title = re.sub(r"^Read\s+", "", title, flags=re.IGNORECASE).strip()
            title = re.split(
                r"\s+[|\-–—]\s+(?:Read|Novel|Chapter|Free|Online|NovelPing)",
                title,
                maxsplit=1,
            )[0].strip()

        cover_url: Optional[str] = None
        og_img = soup.find("meta", property="og:image")
        if og_img and og_img.get("content"):
            cover_url = urljoin(page_url, str(og_img["content"]).strip())
        if not cover_url:
            cover_img = soup.find("img", attrs={"class": re.compile(r"cover|poster|book-img", re.IGNORECASE)})
            if cover_img and cover_img.get("src"):
                cover_url = urljoin(page_url, str(cover_img["src"]).strip())

        synopsis = self._extract_synonym_description(soup)

        author: Optional[str] = None
        author_meta = soup.find("meta", attrs={"name": "author"})
        if author_meta and author_meta.get("content"):
            author = str(author_meta["content"]).strip()
        if not author:
            author_el = soup.find(attrs={"class": re.compile(r"author", re.IGNORECASE)})
            if author_el:
                candidate = author_el.get_text(" ", strip=True)
                candidate = re.sub(r"^author\s*[:\-]\s*", "", candidate, flags=re.IGNORECASE).strip()
                if 1 < len(candidate) <= 80:
                    author = candidate
        if not author:
            author_label = soup.find(string=re.compile(r"^\s*Author\s*:", re.IGNORECASE))
            if author_label and author_label.parent:
                sib = author_label.parent.find_next_sibling()
                if sib:
                    cand = sib.get_text(" ", strip=True)
                    if 1 < len(cand) <= 80:
                        author = cand

        page_text_lower = soup.get_text(" ", strip=True)[:18000].lower()
        detected_genres = [g for g in GENRE_LIST if re.search(rf"\b{re.escape(g.lower())}\b", page_text_lower)]
        detected_themes = [t for t in THEME_LIST if re.search(rf"\b{re.escape(t.lower())}\b", page_text_lower)]

        origin_lang = OriginLanguage.UNKNOWN.value
        if re.search(r"\b(?:chinese|qidian|raws?\s*\(cn\)|xinxia|xianxia|wuxia)\b", page_text_lower):
            origin_lang = OriginLanguage.CN.value
        elif re.search(r"\b(?:korean|kakao|munpia|naver|raws?\s*\(kr\))\b", page_text_lower):
            origin_lang = OriginLanguage.KR.value
        elif re.search(r"\b(?:japanese|syosetu|kakuyomu|light novel|raws?\s*\(jp\))\b", page_text_lower):
            origin_lang = OriginLanguage.JP.value

        latest_chapter, latest_chapter_url = self._extract_latest_chapter_and_url(
            soup, page_url, page_text_lower
        )

        meta = ScrapedMetadata(
            title=title if title and len(title) <= 220 else None,
            author=author,
            synopsis=synopsis,
            cover_url=cover_url if cover_url and cover_url.startswith("http") else None,
            origin_language=origin_lang,
            latest_chapter=latest_chapter,
            latest_chapter_url=latest_chapter_url,
            genres=detected_genres[:5],
            themes=detected_themes[:6],
            http_status=status,
            success=True,
            source_url=page_url,
        )
        meta.extracted_fields = self._collect_extracted_fields(meta)
        return meta

    async def check_link_health(self, url: str) -> int:
        is_safe, _ = is_safe_public_http_url(url)
        if not is_safe:
            return 400
        session = await self._get_session()
        try:
            async with session.head(url, allow_redirects=True) as resp:
                if resp.status in (405, 403):
                    async with session.get(url, allow_redirects=True) as get_resp:
                        return get_resp.status
                return resp.status
        except Exception:
            return 503