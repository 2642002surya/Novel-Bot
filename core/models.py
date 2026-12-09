from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class ReadingStatus(str, Enum):
    UNCLASSIFIED = "Unclassified"
    PLANNED = "Planned"
    READING = "Reading"
    ON_HOLD = "On Hold"
    COMPLETED = "Completed"
    DROPPED = "Dropped"


class ContentRating(str, Enum):
    GENERAL = "General"
    TEEN = "Teen"
    MATURE = "Mature"
    EXPLICIT = "Explicit"


class OriginLanguage(str, Enum):
    UNKNOWN = "UNKNOWN"
    CN = "CN"
    KR = "KR"
    JP = "JP"
    EN = "EN"


class JobStatus(str, Enum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


READING_STATUS_LIST: List[str] = [s.value for s in ReadingStatus]
CONTENT_RATING_LIST: List[str] = [r.value for r in ContentRating]
ORIGIN_LANGUAGE_LIST: List[str] = [l.value for l in OriginLanguage]

GENRE_LIST: List[str] = [
    "Romance",
    "Action",
    "Fantasy",
    "Cultivation",
    "Adventure",
    "Sci-Fi",
    "Mystery",
    "Slice of Life",
    "Historical",
    "Horror",
]

THEME_LIST: List[str] = [
    "Harem",
    "Wealth Protagonist",
    "System",
    "Regression",
    "Reincarnation",
    "Revenge",
    "Kingdom Building",
    "Academy",
    "OP Protagonist",
    "Transmigration",
]

# Brand Design Tokens
BRAND_COLORS: Dict[str, int] = {
    "gold": 0xD4A329,
    "violet": 0x8B5CF6,
    "midnight": 0x0B0F19,
    "emerald": 0x10B981,
    "crimson": 0xEF4444,
    "amber": 0xF59E0B,
}

STATUS_BADGES: Dict[str, str] = {
    ReadingStatus.UNCLASSIFIED.value: "⚪ Unclassified",
    ReadingStatus.PLANNED.value: "⏳ Planned",
    ReadingStatus.READING.value: "📖 Reading",
    ReadingStatus.ON_HOLD.value: "⏸️ On Hold",
    ReadingStatus.COMPLETED.value: "🏆 Completed",
    ReadingStatus.DROPPED.value: "🗑️ Dropped",
}

RATING_BADGES: Dict[str, str] = {
    ContentRating.GENERAL.value: "🟢 General",
    ContentRating.TEEN.value: "🔵 Teen (13+)",
    ContentRating.MATURE.value: "🟠 Mature (16+)",
    ContentRating.EXPLICIT.value: "🔞 Explicit (18+)",
}

# Canonical 10-Category Discord Library Taxonomy
SERVER_TAXONOMY: List[Dict[str, Any]] = [
    {
        "key": "start_here",
        "category": "📌・start-here",
        "nsfw": False,
        "staff_only": False,
        "channels": [
            {"key": "welcome", "name": "welcome", "type": "text", "read_only": True, "nsfw": False},
            {"key": "how_to_use", "name": "how-to-use", "type": "text", "read_only": True, "nsfw": False},
            {"key": "library_rules", "name": "library-rules", "type": "text", "read_only": True, "nsfw": False},
            {"key": "announcements", "name": "announcements", "type": "announcement", "read_only": True, "nsfw": False},
        ],
    },
    {
        "key": "library_navigation",
        "category": "🧭・library-navigation",
        "nsfw": False,
        "staff_only": False,
        "channels": [
            {"key": "master_index", "name": "master-index", "type": "forum", "read_only": True, "nsfw": False},
            {"key": "recently_added", "name": "recently-added", "type": "text", "read_only": True, "nsfw": False},
            {"key": "needs_review", "name": "needs-review", "type": "text", "read_only": False, "nsfw": False, "staff_only": True},
            {"key": "search_help", "name": "search-help", "type": "text", "read_only": False, "nsfw": False},
        ],
    },
    {
        "key": "currently_reading",
        "category": "📖・currently-reading",
        "nsfw": False,
        "staff_only": False,
        "channels": [
            {"key": "reading_updates", "name": "reading-updates", "type": "text", "read_only": True, "nsfw": False},
            {"key": "daily_releases", "name": "daily-releases", "type": "text", "read_only": True, "nsfw": False},
        ],
    },
    {
        "key": "reading_queue",
        "category": "⏳・reading-queue",
        "nsfw": False,
        "staff_only": False,
        "channels": [
            {"key": "planned_to_read", "name": "planned-to-read", "type": "forum", "read_only": True, "nsfw": False},
            {"key": "on_hold", "name": "on-hold", "type": "forum", "read_only": True, "nsfw": False},
            {"key": "dropped", "name": "dropped", "type": "text", "read_only": True, "nsfw": False},
        ],
    },
    {
        "key": "collections",
        "category": "🏷️・collections",
        "nsfw": False,
        "staff_only": False,
        "channels": [
            {"key": "col_romance", "name": "romance", "type": "forum", "read_only": True, "nsfw": False, "tag": "Romance"},
            {"key": "col_cultivation", "name": "cultivation", "type": "forum", "read_only": True, "nsfw": False, "tag": "Cultivation"},
            {"key": "col_system", "name": "system-and-cheat", "type": "forum", "read_only": True, "nsfw": False, "tag": "System"},
            {"key": "col_harem", "name": "harem", "type": "forum", "read_only": True, "nsfw": False, "tag": "Harem"},
            {"key": "col_wealth", "name": "wealth-protagonist", "type": "forum", "read_only": True, "nsfw": False, "tag": "Wealth Protagonist"},
        ],
    },
    {
        "key": "mature_library",
        "category": "🔞・mature-library",
        "nsfw": True,
        "staff_only": False,
        "channels": [
            {"key": "mature_index", "name": "mature-index", "type": "forum", "read_only": True, "nsfw": True},
            {"key": "explicit_index", "name": "explicit-index", "type": "forum", "read_only": True, "nsfw": True},
        ],
    },
    {
        "key": "completed_library",
        "category": "🏆・completed-library",
        "nsfw": False,
        "staff_only": False,
        "channels": [
            {"key": "completed_index", "name": "completed-index", "type": "forum", "read_only": True, "nsfw": False},
            {"key": "genre_collections", "name": "genre-collections", "type": "forum", "read_only": True, "nsfw": False},
        ],
    },
    {
        "key": "favorites",
        "category": "⭐・favorites",
        "nsfw": False,
        "staff_only": False,
        "channels": [
            {"key": "favorite_index", "name": "favorite-index", "type": "forum", "read_only": True, "nsfw": False},
        ],
    },
    {
        "key": "library_operations",
        "category": "🛠️・library-operations",
        "nsfw": False,
        "staff_only": True,
        "channels": [
            {"key": "bot_commands", "name": "bot-commands", "type": "text", "read_only": False, "nsfw": False},
            {"key": "scan_reports", "name": "scan-reports", "type": "text", "read_only": True, "nsfw": False},
            {"key": "build_reports", "name": "build-reports", "type": "text", "read_only": True, "nsfw": False},
            {"key": "audit_log", "name": "audit-log", "type": "text", "read_only": True, "nsfw": False},
        ],
    },
    {
        "key": "community",
        "category": "💬・community",
        "nsfw": False,
        "staff_only": False,
        "channels": [
            {"key": "general_chat", "name": "general-chat", "type": "text", "read_only": False, "nsfw": False},
            {"key": "recommendations", "name": "recommendations", "type": "forum", "read_only": False, "nsfw": False},
            {"key": "reviews", "name": "reviews", "type": "forum", "read_only": False, "nsfw": False},
            {"key": "suggestions", "name": "suggestions", "type": "text", "read_only": False, "nsfw": False},
        ],
    },
]


@dataclass
class MirrorRecord:
    id: Optional[int]
    novel_id: int
    domain: str
    canonical_url: str
    raw_url: str
    domain_chapter_count: int = 0
    priority_rank: int = 100
    http_status: int = 200
    is_primary: bool = False
    last_checked_at: Optional[str] = None
    discovered_by_user_id: Optional[str] = None
    discovered_in_message_id: Optional[str] = None
    discovered_in_channel_name: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "novel_id": self.novel_id,
            "domain": self.domain,
            "canonical_url": self.canonical_url,
            "raw_url": self.raw_url,
            "domain_chapter_count": self.domain_chapter_count,
            "priority_rank": self.priority_rank,
            "http_status": self.http_status,
            "is_primary": bool(self.is_primary),
            "last_checked_at": self.last_checked_at,
            "discovered_by_user_id": self.discovered_by_user_id,
            "discovered_in_message_id": self.discovered_in_message_id,
            "discovered_in_channel_name": self.discovered_in_channel_name,
        }


@dataclass
class NovelRecord:
    id: Optional[int]
    canonical_slug: str
    title: str
    author: Optional[str] = None
    synopsis: Optional[str] = None
    cover_url: Optional[str] = None
    origin_language: str = OriginLanguage.UNKNOWN.value
    reading_status: str = ReadingStatus.UNCLASSIFIED.value
    content_rating: str = ContentRating.GENERAL.value
    latest_chapter: int = 0
    total_chapters: Optional[int] = None
    is_favorite: bool = False
    needs_review: bool = True
    has_dedicated_channel: bool = False
    track_updates: bool = False
    last_notified_chapter: int = 0
    notify_user_id: Optional[str] = None
    review_reason: Optional[str] = None
    metadata_locked: bool = False
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    genres: List[str] = field(default_factory=list)
    themes: List[str] = field(default_factory=list)
    aliases: List[str] = field(default_factory=list)
    mirrors: List[MirrorRecord] = field(default_factory=list)
    avg_rating: Optional[float] = None
    review_count: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "canonical_slug": self.canonical_slug,
            "title": self.title,
            "author": self.author,
            "synopsis": self.synopsis,
            "cover_url": self.cover_url,
            "origin_language": self.origin_language,
            "reading_status": self.reading_status,
            "content_rating": self.content_rating,
            "latest_chapter": self.latest_chapter,
            "total_chapters": self.total_chapters,
            "is_favorite": bool(self.is_favorite),
            "needs_review": bool(self.needs_review),
            "has_dedicated_channel": bool(self.has_dedicated_channel),
            "track_updates": bool(self.track_updates),
            "last_notified_chapter": int(self.last_notified_chapter or 0),
            "notify_user_id": self.notify_user_id,
            "review_reason": self.review_reason,
            "metadata_locked": bool(self.metadata_locked),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "genres": self.genres,
            "themes": self.themes,
            "aliases": self.aliases,
            "mirrors": [m.to_dict() for m in self.mirrors],
            "avg_rating": self.avg_rating,
            "review_count": self.review_count,
        }


@dataclass
class MatchCandidate:
    novel_id: int
    title: str
    canonical_slug: str
    score: float
    reason: str
    matched_query: str = ""
    matched_target: str = ""
    author_match: bool = False