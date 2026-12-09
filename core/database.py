from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

import aiosqlite

from core.models import (
    ContentRating,
    GENRE_LIST,
    JobStatus,
    MirrorRecord,
    NovelRecord,
    OriginLanguage,
    ReadingStatus,
    THEME_LIST,
)
from core.utils import normalize_title, slugify

logger = logging.getLogger("celestial.database")

SCHEMA_VERSION = 3


class DatabaseManager:
    """
    Async SQLite (WAL mode + FTS5) repository serving as the single source of truth
    for both the Discord bot and FastAPI web dashboard.
    """

    def __init__(self, db_path: str = "data/celestial_archive.db") -> None:
        self.db_path = db_path
        self._conn: Optional[aiosqlite.Connection] = None

    async def connect(self) -> None:
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA foreign_keys=ON;")
        await self._conn.execute("PRAGMA synchronous=NORMAL;")
        await self._conn.execute("PRAGMA busy_timeout=5000;")
        await self._initialize_schema()
        logger.info("Connected to SQLite database at %s (WAL + Foreign Keys ON + busy_timeout=5000)", self.db_path)

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("DatabaseManager is not connected. Call await db.connect() first.")
        return self._conn

    async def is_healthy(self) -> bool:
        try:
            if self._conn is None:
                return False
            cur = await self._conn.execute("SELECT 1")
            row = await cur.fetchone()
            return row is not None
        except Exception:
            return False

    @staticmethod
    def _extract_domain(url: str) -> str:
        parsed = urlparse(url.strip())
        host = (parsed.netloc or "").lower()
        if host.startswith("www."):
            host = host[4:]
        return host or "unknown"

    async def _initialize_schema(self) -> None:
        await self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS novels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                canonical_slug TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL,
                author TEXT,
                synopsis TEXT,
                cover_url TEXT,
                origin_language TEXT NOT NULL DEFAULT 'UNKNOWN',
                reading_status TEXT NOT NULL DEFAULT 'Unclassified'
                    CHECK (reading_status IN ('Unclassified', 'Planned', 'Reading', 'On Hold', 'Completed', 'Dropped')),
                content_rating TEXT NOT NULL DEFAULT 'General'
                    CHECK (content_rating IN ('General', 'Teen', 'Mature', 'Explicit')),
                latest_chapter INTEGER NOT NULL DEFAULT 0,
                total_chapters INTEGER,
                is_favorite BOOLEAN NOT NULL DEFAULT 0,
                needs_review BOOLEAN NOT NULL DEFAULT 1,
                has_dedicated_channel BOOLEAN NOT NULL DEFAULT 0,
                track_updates BOOLEAN NOT NULL DEFAULT 0,
                last_notified_chapter INTEGER NOT NULL DEFAULT 0,
                notify_user_id TEXT,
                review_reason TEXT,
                metadata_locked BOOLEAN NOT NULL DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_novels_status ON novels(reading_status);
            CREATE INDEX IF NOT EXISTS idx_novels_rating ON novels(content_rating);
            CREATE INDEX IF NOT EXISTS idx_novels_favorite ON novels(is_favorite);
            CREATE INDEX IF NOT EXISTS idx_novels_review ON novels(needs_review);
            CREATE INDEX IF NOT EXISTS idx_novels_track_updates ON novels(track_updates);

            CREATE TABLE IF NOT EXISTS novel_aliases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                novel_id INTEGER NOT NULL REFERENCES novels(id) ON DELETE CASCADE,
                alias_title TEXT NOT NULL,
                normalized_alias TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'scraper',
                UNIQUE(novel_id, normalized_alias)
            );
            CREATE INDEX IF NOT EXISTS idx_aliases_normalized ON novel_aliases(normalized_alias);

            CREATE TABLE IF NOT EXISTS novel_mirrors (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                novel_id INTEGER NOT NULL REFERENCES novels(id) ON DELETE CASCADE,
                domain TEXT NOT NULL,
                canonical_url TEXT UNIQUE NOT NULL,
                raw_url TEXT NOT NULL,
                domain_chapter_count INTEGER NOT NULL DEFAULT 0,
                priority_rank INTEGER NOT NULL DEFAULT 100,
                http_status INTEGER NOT NULL DEFAULT 200,
                is_primary BOOLEAN NOT NULL DEFAULT 0,
                last_checked_at TIMESTAMP,
                discovered_by_user_id TEXT,
                discovered_in_message_id TEXT,
                discovered_in_channel_name TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_mirrors_novel_id ON novel_mirrors(novel_id);
            CREATE INDEX IF NOT EXISTS idx_mirrors_domain ON novel_mirrors(domain);

            CREATE TABLE IF NOT EXISTS tags (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                tag_type TEXT NOT NULL CHECK (tag_type IN ('genre', 'theme')),
                discord_channel_id TEXT
            );

            CREATE TABLE IF NOT EXISTS novel_tags (
                novel_id INTEGER NOT NULL REFERENCES novels(id) ON DELETE CASCADE,
                tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
                PRIMARY KEY (novel_id, tag_id)
            );

            CREATE TABLE IF NOT EXISTS user_reading_progress (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                novel_id INTEGER NOT NULL REFERENCES novels(id) ON DELETE CASCADE,
                reading_status TEXT NOT NULL DEFAULT 'Reading',
                last_read_chapter INTEGER NOT NULL DEFAULT 0,
                personal_rating INTEGER CHECK (personal_rating IS NULL OR (personal_rating >= 1 AND personal_rating <= 10)),
                reading_notes TEXT,
                re_read_count INTEGER NOT NULL DEFAULT 0,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_id, novel_id)
            );

            CREATE TABLE IF NOT EXISTS community_reviews (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                novel_id INTEGER NOT NULL REFERENCES novels(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL,
                username TEXT NOT NULL,
                rating INTEGER NOT NULL CHECK (rating >= 1 AND rating <= 10),
                review_text TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(novel_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS discord_publications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                novel_id INTEGER NOT NULL REFERENCES novels(id) ON DELETE CASCADE,
                guild_id TEXT NOT NULL,
                channel_id TEXT NOT NULL,
                thread_id TEXT,
                message_id TEXT NOT NULL,
                publication_type TEXT NOT NULL,
                payload_hash TEXT NOT NULL,
                last_synced_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(novel_id, guild_id, channel_id, publication_type)
            );

            CREATE TABLE IF NOT EXISTS channel_scan_state (
                guild_id TEXT NOT NULL,
                channel_id TEXT NOT NULL,
                last_message_id TEXT NOT NULL,
                last_scanned_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (guild_id, channel_id)
            );

            CREATE TABLE IF NOT EXISTS guild_config (
                guild_id TEXT PRIMARY KEY,
                auto_scan_enabled BOOLEAN NOT NULL DEFAULT 1,
                max_dedicated_channels INTEGER NOT NULL DEFAULT 25,
                taxonomy_map_json TEXT NOT NULL DEFAULT '{}',
                daily_digest_channel_id TEXT,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS background_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT,
                job_type TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'PENDING',
                target_id TEXT,
                checkpoint_cursor TEXT,
                items_processed INTEGER NOT NULL DEFAULT 0,
                items_total INTEGER NOT NULL DEFAULT 0,
                error_log TEXT,
                started_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                finished_at TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id TEXT,
                actor_type TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                action TEXT NOT NULL,
                entity_type TEXT NOT NULL,
                entity_id TEXT NOT NULL,
                diff_json TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS ignored_duplicates (
                novel_id_a INTEGER NOT NULL,
                novel_id_b INTEGER NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (novel_id_a, novel_id_b)
            );

            CREATE TABLE IF NOT EXISTS ignored_novels (
                guild_id TEXT NOT NULL,
                novel_slug TEXT NOT NULL,
                ignored_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (guild_id, novel_slug)
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS novels_fts USING fts5(
                novel_id UNINDEXED,
                title,
                author,
                aliases,
                synopsis
            );
            """
        )

        # Safe column migrations for existing databases
        for alter_sql in (
            "ALTER TABLE novel_mirrors ADD COLUMN discovered_in_channel_name TEXT",
            "ALTER TABLE novels ADD COLUMN track_updates BOOLEAN NOT NULL DEFAULT 0",
            "ALTER TABLE novels ADD COLUMN last_notified_chapter INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE novels ADD COLUMN notify_user_id TEXT",
        ):
            try:
                await self.conn.execute(alter_sql)
            except Exception:
                pass

        # Seed canonical genres and themes
        for g in GENRE_LIST:
            await self.conn.execute(
                "INSERT OR IGNORE INTO tags (name, tag_type) VALUES (?, 'genre')", (g,)
            )
        for t in THEME_LIST:
            await self.conn.execute(
                "INSERT OR IGNORE INTO tags (name, tag_type) VALUES (?, 'theme')", (t,)
            )

        await self._migrate_v1_if_present()
        await self.conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (version) VALUES (?)", (SCHEMA_VERSION,)
        )
        await self.conn.commit()

    async def _migrate_v1_if_present(self) -> None:
        """Detect legacy v1 tables (e.g., novel_sources) and migrate them non-destructively."""
        cur = await self.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='novel_sources'"
        )
        legacy_table = await cur.fetchone()
        if not legacy_table:
            return

        cur_check = await self.conn.execute("SELECT version FROM schema_migrations WHERE version = 2")
        if await cur_check.fetchone():
            return

        logger.info("Detected legacy v1 tables; executing v1 -> v2 data migration...")
        cur_rows = await self.conn.execute("SELECT * FROM novel_sources")
        rows = await cur_rows.fetchall()
        for row in rows:
            row_dict = dict(row)
            url = row_dict.get("url") or row_dict.get("source_url")
            title = row_dict.get("title") or row_dict.get("novel_name") or "Untitled Novel"
            if not url:
                continue
            status_raw = str(row_dict.get("status") or "Unclassified").title()
            if status_raw not in ReadingStatus._value2member_map_:
                status_raw = ReadingStatus.UNCLASSIFIED.value
            is_fav = bool(row_dict.get("is_favorite") or row_dict.get("favorite") or 0)
            await self.create_novel(
                title=title,
                canonical_url=url,
                raw_url=url,
                domain=row_dict.get("domain") or "unknown",
                reading_status=status_raw,
                is_favorite=is_fav,
                needs_review=True,
                review_reason="Migrated from v1 database",
                discovered_in_channel_name=row_dict.get("channel_name"),
            )
        logger.info("Completed v1 -> v2 migration of %d legacy records.", len(rows))

    async def _sync_fts(self, novel_id: int) -> None:
        cur = await self.conn.execute(
            "SELECT title, author, synopsis FROM novels WHERE id = ?", (novel_id,)
        )
        row = await cur.fetchone()
        if not row:
            await self.conn.execute("DELETE FROM novels_fts WHERE novel_id = ?", (novel_id,))
            return
        alias_cur = await self.conn.execute(
            "SELECT alias_title FROM novel_aliases WHERE novel_id = ?", (novel_id,)
        )
        aliases = " | ".join(r["alias_title"] for r in await alias_cur.fetchall())
        await self.conn.execute("DELETE FROM novels_fts WHERE novel_id = ?", (novel_id,))
        await self.conn.execute(
            "INSERT INTO novels_fts (novel_id, title, author, aliases, synopsis) VALUES (?, ?, ?, ?, ?)",
            (novel_id, row["title"] or "", row["author"] or "", aliases, row["synopsis"] or ""),
        )

    # -------------------------------------------------------------------------
    # Per-Novel Ignore / Blacklist Helpers
    # -------------------------------------------------------------------------

    async def ignore_novel_slug(self, guild_id: str, novel_slug: str) -> None:
        clean = slugify(novel_slug)
        await self.conn.execute(
            "INSERT OR IGNORE INTO ignored_novels (guild_id, novel_slug) VALUES (?, ?)",
            (str(guild_id), clean),
        )
        await self.conn.commit()

    async def unignore_novel_slug(self, guild_id: str, novel_slug: str) -> bool:
        clean = slugify(novel_slug)
        cur = await self.conn.execute(
            "DELETE FROM ignored_novels WHERE guild_id = ? AND novel_slug = ?",
            (str(guild_id), clean),
        )
        await self.conn.commit()
        return cur.rowcount > 0

    async def get_ignored_novel_slugs(self, guild_id: str) -> set[str]:
        cur = await self.conn.execute(
            "SELECT novel_slug FROM ignored_novels WHERE guild_id = ?",
            (str(guild_id),),
        )
        return {r["novel_slug"] for r in await cur.fetchall()}

    # -------------------------------------------------------------------------
    # Novel & Mirror CRUD
    # -------------------------------------------------------------------------

    async def get_novel_by_canonical_url(self, canonical_url: str) -> Optional[NovelRecord]:
        cur = await self.conn.execute(
            "SELECT novel_id FROM novel_mirrors WHERE canonical_url = ?", (canonical_url,)
        )
        row = await cur.fetchone()
        if not row:
            return None
        return await self.get_novel_by_id(row["novel_id"])

    async def get_novel_by_id(self, novel_id: int) -> Optional[NovelRecord]:
        cur = await self.conn.execute("SELECT * FROM novels WHERE id = ?", (novel_id,))
        row = await cur.fetchone()
        if not row:
            return None
        return await self._hydrate_novel(dict(row))

    async def _hydrate_novel(self, row: Dict[str, Any]) -> NovelRecord:
        novel_id = row["id"]

        tag_cur = await self.conn.execute(
            """
            SELECT t.name, t.tag_type
            FROM tags t
            JOIN novel_tags nt ON nt.tag_id = t.id
            WHERE nt.novel_id = ?
            ORDER BY t.name ASC
            """,
            (novel_id,),
        )
        genres: List[str] = []
        themes: List[str] = []
        for tr in await tag_cur.fetchall():
            if tr["tag_type"] == "genre":
                genres.append(tr["name"])
            else:
                themes.append(tr["name"])

        alias_cur = await self.conn.execute(
            "SELECT alias_title FROM novel_aliases WHERE novel_id = ? ORDER BY id ASC",
            (novel_id,),
        )
        aliases = [ar["alias_title"] for ar in await alias_cur.fetchall()]

        mirror_cur = await self.conn.execute(
            """
            SELECT * FROM novel_mirrors
            WHERE novel_id = ?
            ORDER BY is_primary DESC, priority_rank ASC, id ASC
            """,
            (novel_id,),
        )
        mirrors = [
            MirrorRecord(
                id=mr["id"],
                novel_id=mr["novel_id"],
                domain=mr["domain"],
                canonical_url=mr["canonical_url"],
                raw_url=mr["raw_url"],
                domain_chapter_count=mr["domain_chapter_count"],
                priority_rank=mr["priority_rank"],
                http_status=mr["http_status"],
                is_primary=bool(mr["is_primary"]),
                last_checked_at=mr["last_checked_at"],
                discovered_by_user_id=mr["discovered_by_user_id"],
                discovered_in_message_id=mr["discovered_in_message_id"],
                discovered_in_channel_name=mr["discovered_in_channel_name"],
            )
            for mr in await mirror_cur.fetchall()
        ]

        rev_cur = await self.conn.execute(
            "SELECT AVG(rating) AS avg_r, COUNT(*) AS cnt FROM community_reviews WHERE novel_id = ?",
            (novel_id,),
        )
        rev_row = await rev_cur.fetchone()
        avg_rating = round(float(rev_row["avg_r"]), 2) if rev_row and rev_row["avg_r"] is not None else None
        review_count = int(rev_row["cnt"]) if rev_row else 0

        return NovelRecord(
            id=novel_id,
            canonical_slug=row["canonical_slug"],
            title=row["title"],
            author=row["author"],
            synopsis=row["synopsis"],
            cover_url=row["cover_url"],
            origin_language=row["origin_language"],
            reading_status=row["reading_status"],
            content_rating=row["content_rating"],
            latest_chapter=row["latest_chapter"],
            total_chapters=row["total_chapters"],
            is_favorite=bool(row["is_favorite"]),
            needs_review=bool(row["needs_review"]),
            has_dedicated_channel=bool(row["has_dedicated_channel"]),
            track_updates=bool(row.get("track_updates", 0)),
            last_notified_chapter=int(row.get("last_notified_chapter") or 0),
            notify_user_id=row.get("notify_user_id"),
            review_reason=row["review_reason"],
            metadata_locked=bool(row["metadata_locked"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            genres=genres,
            themes=themes,
            aliases=aliases,
            mirrors=mirrors,
            avg_rating=avg_rating,
            review_count=review_count,
        )

    async def _ensure_unique_slug(self, base_title: str) -> str:
        base_slug = slugify(base_title)
        slug = base_slug
        counter = 2
        while True:
            cur = await self.conn.execute("SELECT id FROM novels WHERE canonical_slug = ?", (slug,))
            if not await cur.fetchone():
                return slug
            slug = f"{base_slug}-{counter}"
            counter += 1

    async def create_novel(
        self,
        title: str,
        canonical_url: str,
        raw_url: str,
        domain: str,
        author: Optional[str] = None,
        synopsis: Optional[str] = None,
        cover_url: Optional[str] = None,
        origin_language: str = OriginLanguage.UNKNOWN.value,
        reading_status: str = ReadingStatus.UNCLASSIFIED.value,
        content_rating: str = ContentRating.GENERAL.value,
        latest_chapter: int = 0,
        total_chapters: Optional[int] = None,
        is_favorite: bool = False,
        needs_review: bool = True,
        review_reason: Optional[str] = None,
        genres: Optional[List[str]] = None,
        themes: Optional[List[str]] = None,
        aliases: Optional[List[str]] = None,
        discovered_by_user_id: Optional[str] = None,
        discovered_in_message_id: Optional[str] = None,
        discovered_in_channel_name: Optional[str] = None,
    ) -> NovelRecord:
        existing = await self.get_novel_by_canonical_url(canonical_url)
        if existing:
            return existing

        unique_slug = await self._ensure_unique_slug(title)
        cur = await self.conn.execute(
            """
            INSERT INTO novels (
                canonical_slug, title, author, synopsis, cover_url, origin_language,
                reading_status, content_rating, latest_chapter, total_chapters,
                is_favorite, needs_review, last_notified_chapter, notify_user_id, review_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                unique_slug,
                title.strip(),
                author,
                synopsis,
                cover_url,
                origin_language,
                reading_status,
                content_rating,
                latest_chapter,
                total_chapters,
                int(is_favorite),
                int(needs_review),
                latest_chapter,
                discovered_by_user_id if discovered_by_user_id and discovered_by_user_id.isdigit() else None,
                review_reason,
            ),
        )
        novel_id = cur.lastrowid

        await self.conn.execute(
            """
            INSERT INTO novel_mirrors (
                novel_id, domain, canonical_url, raw_url, domain_chapter_count,
                priority_rank, is_primary, discovered_by_user_id, discovered_in_message_id,
                discovered_in_channel_name
            ) VALUES (?, ?, ?, ?, ?, 10, 1, ?, ?, ?)
            """,
            (
                novel_id,
                domain,
                canonical_url,
                raw_url,
                latest_chapter,
                discovered_by_user_id,
                discovered_in_message_id,
                discovered_in_channel_name,
            ),
        )

        all_aliases = [title.strip()] + (aliases or [])
        for al in all_aliases:
            norm = normalize_title(al)
            if norm:
                await self.conn.execute(
                    "INSERT OR IGNORE INTO novel_aliases (novel_id, alias_title, normalized_alias, source) VALUES (?, ?, ?, 'scraper')",
                    (novel_id, al.strip(), norm),
                )

        if genres or themes:
            await self.set_novel_tags(novel_id, genres or [], themes or [], commit=False)

        await self._sync_fts(novel_id)
        await self.conn.commit()
        created = await self.get_novel_by_id(novel_id)
        assert created is not None
        return created

    async def attach_mirror(
        self,
        novel_id: int,
        domain: str,
        canonical_url: str,
        raw_url: str,
        chapter_count: int = 0,
        discovered_by_user_id: Optional[str] = None,
        discovered_in_message_id: Optional[str] = None,
        discovered_in_channel_name: Optional[str] = None,
    ) -> None:
        await self.conn.execute(
            """
            INSERT OR IGNORE INTO novel_mirrors (
                novel_id, domain, canonical_url, raw_url, domain_chapter_count,
                priority_rank, is_primary, discovered_by_user_id, discovered_in_message_id,
                discovered_in_channel_name
            ) VALUES (?, ?, ?, ?, ?, 100, 0, ?, ?, ?)
            """,
            (
                novel_id,
                domain,
                canonical_url,
                raw_url,
                chapter_count,
                discovered_by_user_id,
                discovered_in_message_id,
                discovered_in_channel_name,
            ),
        )
        if chapter_count > 0:
            await self.conn.execute(
                """
                UPDATE novels
                SET latest_chapter = MAX(latest_chapter, ?), updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (chapter_count, novel_id),
            )
        await self.conn.commit()

    async def replace_primary_mirror_url(
        self, novel_id: int, new_url: str
    ) -> Optional[Tuple[Optional[str], str, Optional[str]]]:
        clean_url = new_url.strip()
        new_domain = self._extract_domain(clean_url)

        cur = await self.conn.execute(
            """
            SELECT id, canonical_url, discovered_in_message_id
            FROM novel_mirrors
            WHERE novel_id = ?
            ORDER BY is_primary DESC, priority_rank ASC, id ASC
            LIMIT 1
            """,
            (novel_id,),
        )
        row = await cur.fetchone()
        if row:
            old_url = str(row["canonical_url"])
            msg_id = row["discovered_in_message_id"]
            await self.conn.execute(
                """
                UPDATE novel_mirrors
                SET domain = ?, canonical_url = ?, raw_url = ?, http_status = 200,
                    is_primary = 1, priority_rank = 1, last_checked_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (new_domain, clean_url, clean_url, row["id"]),
            )
            await self.conn.commit()
            return (old_url, clean_url, msg_id)

        await self.conn.execute(
            """
            INSERT INTO novel_mirrors (
                novel_id, domain, canonical_url, raw_url, domain_chapter_count,
                priority_rank, http_status, is_primary, last_checked_at
            ) VALUES (?, ?, ?, ?, 0, 1, 200, 1, CURRENT_TIMESTAMP)
            """,
            (novel_id, new_domain, clean_url, clean_url),
        )
        await self.conn.commit()
        return (None, clean_url, None)

    async def update_mirror_url(
        self, mirror_id: int, new_url: str
    ) -> Optional[Tuple[int, str, str, Optional[str]]]:
        cur = await self.conn.execute(
            "SELECT novel_id, canonical_url, discovered_in_message_id FROM novel_mirrors WHERE id = ?",
            (mirror_id,),
        )
        row = await cur.fetchone()
        if not row:
            return None
        clean_url = new_url.strip()
        new_domain = self._extract_domain(clean_url)
        await self.conn.execute(
            """
            UPDATE novel_mirrors
            SET domain = ?, canonical_url = ?, raw_url = ?, http_status = 200,
                last_checked_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (new_domain, clean_url, clean_url, mirror_id),
        )
        await self.conn.execute(
            "UPDATE novels SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (row["novel_id"],),
        )
        await self.conn.commit()
        return (
            int(row["novel_id"]),
            str(row["canonical_url"]),
            clean_url,
            row["discovered_in_message_id"],
        )

    async def delete_mirror(self, mirror_id: int) -> Optional[int]:
        cur = await self.conn.execute(
            "SELECT novel_id, is_primary FROM novel_mirrors WHERE id = ?",
            (mirror_id,),
        )
        row = await cur.fetchone()
        if not row:
            return None
        novel_id = int(row["novel_id"])
        was_primary = bool(row["is_primary"])
        await self.conn.execute("DELETE FROM novel_mirrors WHERE id = ?", (mirror_id,))

        if was_primary:
            next_cur = await self.conn.execute(
                "SELECT id FROM novel_mirrors WHERE novel_id = ? ORDER BY priority_rank ASC, id ASC LIMIT 1",
                (novel_id,),
            )
            nxt = await next_cur.fetchone()
            if nxt:
                await self.conn.execute(
                    "UPDATE novel_mirrors SET is_primary = 1, priority_rank = 1 WHERE id = ?",
                    (nxt["id"],),
                )

        await self.conn.execute(
            "UPDATE novels SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (novel_id,),
        )
        await self.conn.commit()
        return novel_id

    async def list_tracked_novels(self, limit: int = 250) -> List[NovelRecord]:
        cur = await self.conn.execute(
            "SELECT * FROM novels WHERE track_updates = 1 ORDER BY updated_at ASC LIMIT ?",
            (limit,),
        )
        rows = await cur.fetchall()
        return [await self._hydrate_novel(dict(r)) for r in rows]

    async def add_alias(self, novel_id: int, alias_title: str, source: str = "manual") -> None:
        norm = normalize_title(alias_title)
        if not norm:
            return
        await self.conn.execute(
            "INSERT OR IGNORE INTO novel_aliases (novel_id, alias_title, normalized_alias, source) VALUES (?, ?, ?, ?)",
            (novel_id, alias_title.strip(), norm, source),
        )
        await self._sync_fts(novel_id)
        await self.conn.commit()

    async def set_novel_tags(
        self,
        novel_id: int,
        genres: Sequence[str],
        themes: Sequence[str],
        commit: bool = True,
    ) -> None:
        await self.conn.execute("DELETE FROM novel_tags WHERE novel_id = ?", (novel_id,))
        for g in genres:
            if g in GENRE_LIST:
                await self.conn.execute(
                    """
                    INSERT OR IGNORE INTO novel_tags (novel_id, tag_id)
                    SELECT ?, id FROM tags WHERE name = ? AND tag_type = 'genre'
                    """,
                    (novel_id, g),
                )
        for t in themes:
            if t in THEME_LIST:
                await self.conn.execute(
                    """
                    INSERT OR IGNORE INTO novel_tags (novel_id, tag_id)
                    SELECT ?, id FROM tags WHERE name = ? AND tag_type = 'theme'
                    """,
                    (novel_id, t),
                )
        if commit:
            await self.conn.commit()

    async def update_novel(self, novel_id: int, updates: Dict[str, Any]) -> Optional[NovelRecord]:
        allowed_fields = {
            "title",
            "author",
            "synopsis",
            "cover_url",
            "origin_language",
            "reading_status",
            "content_rating",
            "latest_chapter",
            "total_chapters",
            "is_favorite",
            "needs_review",
            "has_dedicated_channel",
            "track_updates",
            "last_notified_chapter",
            "notify_user_id",
            "review_reason",
            "metadata_locked",
        }
        set_clauses: List[str] = []
        values: List[Any] = []

        for key, val in updates.items():
            if key in allowed_fields:
                if key in {
                    "is_favorite",
                    "needs_review",
                    "has_dedicated_channel",
                    "track_updates",
                    "metadata_locked",
                }:
                    val = int(bool(val))
                set_clauses.append(f"{key} = ?")
                values.append(val)

        if set_clauses:
            set_clauses.append("updated_at = CURRENT_TIMESTAMP")
            values.append(novel_id)
            await self.conn.execute(
                f"UPDATE novels SET {', '.join(set_clauses)} WHERE id = ?",
                tuple(values),
            )

        if "genres" in updates or "themes" in updates:
            current = await self.get_novel_by_id(novel_id)
            if current:
                new_genres = updates.get("genres", current.genres)
                new_themes = updates.get("themes", current.themes)
                await self.set_novel_tags(novel_id, new_genres, new_themes, commit=False)

        if "aliases" in updates and isinstance(updates["aliases"], list):
            await self.conn.execute("DELETE FROM novel_aliases WHERE novel_id = ?", (novel_id,))
            for al in updates["aliases"]:
                norm = normalize_title(al)
                if norm:
                    await self.conn.execute(
                        "INSERT OR IGNORE INTO novel_aliases (novel_id, alias_title, normalized_alias, source) VALUES (?, ?, ?, 'manual')",
                        (novel_id, al.strip(), norm),
                    )

        await self._sync_fts(novel_id)
        await self.conn.commit()
        return await self.get_novel_by_id(novel_id)

    async def delete_novel(self, novel_id: int) -> bool:
        cur = await self.conn.execute("DELETE FROM novels WHERE id = ?", (novel_id,))
        await self.conn.execute("DELETE FROM novels_fts WHERE novel_id = ?", (novel_id,))
        await self.conn.commit()
        return cur.rowcount > 0

    async def merge_novels(self, source_id: int, target_id: int) -> Optional[NovelRecord]:
        """Merge source_id into target_id, consolidating mirrors, aliases, tags, and reviews."""
        if source_id == target_id:
            return await self.get_novel_by_id(target_id)
        source = await self.get_novel_by_id(source_id)
        target = await self.get_novel_by_id(target_id)
        if not source or not target:
            return None

        await self.conn.execute(
            "UPDATE novel_mirrors SET novel_id = ?, is_primary = 0 WHERE novel_id = ?",
            (target_id, source_id),
        )
        for al in [source.title] + source.aliases:
            norm = normalize_title(al)
            if norm:
                await self.conn.execute(
                    "INSERT OR IGNORE INTO novel_aliases (novel_id, alias_title, normalized_alias, source) VALUES (?, ?, ?, 'merge')",
                    (target_id, al, norm),
                )
        merged_genres = sorted(set(target.genres + source.genres))
        merged_themes = sorted(set(target.themes + source.themes))
        await self.set_novel_tags(target_id, merged_genres, merged_themes, commit=False)

        await self.conn.execute(
            """
            UPDATE novels
            SET author = COALESCE(author, ?),
                synopsis = COALESCE(synopsis, ?),
                cover_url = COALESCE(cover_url, ?),
                latest_chapter = MAX(latest_chapter, ?),
                last_notified_chapter = MAX(last_notified_chapter, ?),
                is_favorite = MAX(is_favorite, ?),
                track_updates = MAX(track_updates, ?),
                notify_user_id = COALESCE(notify_user_id, ?),
                needs_review = 0,
                review_reason = NULL,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                source.author,
                source.synopsis,
                source.cover_url,
                source.latest_chapter,
                source.last_notified_chapter,
                int(source.is_favorite),
                int(source.track_updates),
                source.notify_user_id,
                target_id,
            ),
        )

        await self.conn.execute("DELETE FROM novels WHERE id = ?", (source_id,))
        await self.conn.execute("DELETE FROM novels_fts WHERE novel_id = ?", (source_id,))
        await self._sync_fts(target_id)
        await self.conn.commit()
        return await self.get_novel_by_id(target_id)

    async def ignore_duplicate_pair(self, id_a: int, id_b: int) -> None:
        low, high = sorted((id_a, id_b))
        await self.conn.execute(
            "INSERT OR IGNORE INTO ignored_duplicates (novel_id_a, novel_id_b) VALUES (?, ?)",
            (low, high),
        )
        await self.conn.commit()

    async def is_pair_ignored(self, id_a: int, id_b: int) -> bool:
        low, high = sorted((id_a, id_b))
        cur = await self.conn.execute(
            "SELECT 1 FROM ignored_duplicates WHERE novel_id_a = ? AND novel_id_b = ?",
            (low, high),
        )
        return (await cur.fetchone()) is not None

    # -------------------------------------------------------------------------
    # Search, Filtering & Pagination
    # -------------------------------------------------------------------------

    async def list_novels(
        self,
        query: Optional[str] = None,
        reading_status: Optional[str] = None,
        content_rating: Optional[str] = None,
        tag: Optional[str] = None,
        domain: Optional[str] = None,
        is_favorite: Optional[bool] = None,
        needs_review: Optional[bool] = None,
        track_updates: Optional[bool] = None,
        sort_by: str = "updated_desc",
        page: int = 1,
        limit: int = 25,
    ) -> Tuple[List[NovelRecord], int]:
        where_clauses: List[str] = ["1=1"]
        params: List[Any] = []

        if query and query.strip():
            sanitized = re.sub(r'["\'*]', " ", query.strip())
            fts_terms = " ".join(f"{tok}*" for tok in sanitized.split() if tok)
            if fts_terms:
                where_clauses.append(
                    "n.id IN (SELECT novel_id FROM novels_fts WHERE novels_fts MATCH ?)"
                )
                params.append(fts_terms)

        if reading_status and reading_status != "ALL":
            where_clauses.append("n.reading_status = ?")
            params.append(reading_status)

        if content_rating and content_rating != "ALL":
            where_clauses.append("n.content_rating = ?")
            params.append(content_rating)

        if tag and tag != "ALL":
            where_clauses.append(
                """
                n.id IN (
                    SELECT nt.novel_id FROM novel_tags nt
                    JOIN tags t ON t.id = nt.tag_id
                    WHERE t.name = ?
                )
                """
            )
            params.append(tag)

        if domain and domain != "ALL":
            where_clauses.append(
                "n.id IN (SELECT novel_id FROM novel_mirrors WHERE domain = ?)"
            )
            params.append(domain)

        if is_favorite is not None:
            where_clauses.append("n.is_favorite = ?")
            params.append(int(is_favorite))

        if needs_review is not None:
            where_clauses.append("n.needs_review = ?")
            params.append(int(needs_review))

        if track_updates is not None:
            where_clauses.append("n.track_updates = ?")
            params.append(int(track_updates))

        where_sql = " AND ".join(where_clauses)

        order_map = {
            "updated_desc": "n.updated_at DESC, n.id DESC",
            "created_desc": "n.created_at DESC, n.id DESC",
            "title_asc": "n.title ASC",
            "chapters_desc": "n.latest_chapter DESC, n.title ASC",
        }
        order_sql = order_map.get(sort_by, "n.updated_at DESC, n.id DESC")

        count_cur = await self.conn.execute(
            f"SELECT COUNT(*) AS total FROM novels n WHERE {where_sql}",
            tuple(params),
        )
        total = int((await count_cur.fetchone())["total"])

        offset = max(0, (page - 1) * limit)
        data_cur = await self.conn.execute(
            f"SELECT * FROM novels n WHERE {where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?",
            tuple(params + [limit, offset]),
        )
        rows = await data_cur.fetchall()
        records = [await self._hydrate_novel(dict(r)) for r in rows]
        return records, total

    async def get_all_matching_candidates(self) -> List[Dict[str, Any]]:
        cur = await self.conn.execute(
            """
            SELECT n.id, n.title, n.canonical_slug, n.author,
                   GROUP_CONCAT(na.normalized_alias, '||') AS norm_aliases
            FROM novels n
            LEFT JOIN novel_aliases na ON na.novel_id = n.id
            GROUP BY n.id
            """
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_random_novel(
        self,
        genre: Optional[str] = None,
        reading_status: Optional[str] = None,
        exclude_explicit: bool = True,
    ) -> Optional[NovelRecord]:
        clauses = ["1=1"]
        params: List[Any] = []
        if exclude_explicit:
            clauses.append("n.content_rating != 'Explicit'")
        if reading_status:
            clauses.append("n.reading_status = ?")
            params.append(reading_status)
        if genre:
            clauses.append(
                """
                n.id IN (
                    SELECT nt.novel_id FROM novel_tags nt
                    JOIN tags t ON t.id = nt.tag_id
                    WHERE t.name = ?
                )
                """
            )
            params.append(genre)
        cur = await self.conn.execute(
            f"SELECT * FROM novels n WHERE {' AND '.join(clauses)} ORDER BY RANDOM() LIMIT 1",
            tuple(params),
        )
        row = await cur.fetchone()
        return await self._hydrate_novel(dict(row)) if row else None

    # -------------------------------------------------------------------------
    # User Reading Progress & Community Reviews
    # -------------------------------------------------------------------------

    async def upsert_user_progress(
        self,
        user_id: str,
        novel_id: int,
        reading_status: Optional[str] = None,
        last_read_chapter: Optional[int] = None,
        personal_rating: Optional[int] = None,
        reading_notes: Optional[str] = None,
    ) -> Dict[str, Any]:
        cur = await self.conn.execute(
            "SELECT * FROM user_reading_progress WHERE user_id = ? AND novel_id = ?",
            (user_id, novel_id),
        )
        existing = await cur.fetchone()
        if existing:
            new_status = reading_status or existing["reading_status"]
            new_chap = last_read_chapter if last_read_chapter is not None else existing["last_read_chapter"]
            new_rating = personal_rating if personal_rating is not None else existing["personal_rating"]
            new_notes = reading_notes if reading_notes is not None else existing["reading_notes"]
            await self.conn.execute(
                """
                UPDATE user_reading_progress
                SET reading_status = ?, last_read_chapter = ?, personal_rating = ?,
                    reading_notes = ?, updated_at = CURRENT_TIMESTAMP
                WHERE user_id = ? AND novel_id = ?
                """,
                (new_status, new_chap, new_rating, new_notes, user_id, novel_id),
            )
        else:
            new_status = reading_status or ReadingStatus.READING.value
            new_chap = last_read_chapter or 0
            new_rating = personal_rating
            new_notes = reading_notes
            await self.conn.execute(
                """
                INSERT INTO user_reading_progress (
                    user_id, novel_id, reading_status, last_read_chapter, personal_rating, reading_notes
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (user_id, novel_id, new_status, new_chap, new_rating, new_notes),
            )

        # Keep legacy user_reading table synchronized if present so /community & /reading share data
        try:
            await self.conn.execute(
                """
                INSERT INTO user_reading (user_id, novel_id, status, last_read_chapter, personal_rating, notes, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(user_id, novel_id) DO UPDATE SET
                    status = excluded.status,
                    last_read_chapter = excluded.last_read_chapter,
                    personal_rating = COALESCE(excluded.personal_rating, user_reading.personal_rating),
                    notes = COALESCE(excluded.notes, user_reading.notes),
                    updated_at = CURRENT_TIMESTAMP
                """,
                (user_id, novel_id, new_status, new_chap, new_rating, new_notes),
            )
        except Exception:
            pass

        await self.conn.commit()
        cur2 = await self.conn.execute(
            "SELECT * FROM user_reading_progress WHERE user_id = ? AND novel_id = ?",
            (user_id, novel_id),
        )
        return dict(await cur2.fetchone())

    async def get_user_reading_list(self, user_id: str) -> List[Dict[str, Any]]:
        cur = await self.conn.execute(
            """
            SELECT urp.*, n.title, n.canonical_slug, n.latest_chapter, n.cover_url
            FROM user_reading_progress urp
            JOIN novels n ON n.id = urp.novel_id
            WHERE urp.user_id = ?
            ORDER BY urp.updated_at DESC
            """,
            (user_id,),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def add_community_review(
        self, novel_id: int, user_id: str, username: str, rating: int, review_text: str
    ) -> None:
        await self.conn.execute(
            """
            INSERT INTO community_reviews (novel_id, user_id, username, rating, review_text)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(novel_id, user_id) DO UPDATE SET
                rating = excluded.rating,
                review_text = excluded.review_text,
                created_at = CURRENT_TIMESTAMP
            """,
            (novel_id, user_id, username, rating, review_text.strip()),
        )
        await self.conn.commit()

    # -------------------------------------------------------------------------
    # Checkpoints, Guild Config, Publications, Jobs & Audit Logs
    # -------------------------------------------------------------------------

    async def get_scan_checkpoint(self, guild_id: str, channel_id: str) -> Optional[str]:
        cur = await self.conn.execute(
            "SELECT last_message_id FROM channel_scan_state WHERE guild_id = ? AND channel_id = ?",
            (guild_id, channel_id),
        )
        row = await cur.fetchone()
        return str(row["last_message_id"]) if row else None

    async def set_scan_checkpoint(self, guild_id: str, channel_id: str, last_message_id: str) -> None:
        await self.conn.execute(
            """
            INSERT INTO channel_scan_state (guild_id, channel_id, last_message_id, last_scanned_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(guild_id, channel_id) DO UPDATE SET
                last_message_id = excluded.last_message_id,
                last_scanned_at = CURRENT_TIMESTAMP
            """,
            (guild_id, channel_id, str(last_message_id)),
        )
        await self.conn.commit()

    async def get_guild_config(self, guild_id: str) -> Dict[str, Any]:
        cur = await self.conn.execute("SELECT * FROM guild_config WHERE guild_id = ?", (str(guild_id),))
        row = await cur.fetchone()
        if not row:
            await self.conn.execute(
                "INSERT INTO guild_config (guild_id) VALUES (?)", (str(guild_id),)
            )
            await self.conn.commit()
            return {
                "guild_id": str(guild_id),
                "auto_scan_enabled": True,
                "max_dedicated_channels": int(os.getenv("MAX_DEDICATED_CHANNELS", "25")),
                "taxonomy_map": {},
                "daily_digest_channel_id": None,
            }
        data = dict(row)
        data["auto_scan_enabled"] = bool(data["auto_scan_enabled"])
        try:
            data["taxonomy_map"] = json.loads(data.get("taxonomy_map_json") or "{}")
        except json.JSONDecodeError:
            data["taxonomy_map"] = {}
        return data

    async def update_guild_config(
        self,
        guild_id: str,
        auto_scan_enabled: Optional[bool] = None,
        max_dedicated_channels: Optional[int] = None,
        taxonomy_map: Optional[Dict[str, str]] = None,
        daily_digest_channel_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        current = await self.get_guild_config(guild_id)
        new_auto = current["auto_scan_enabled"] if auto_scan_enabled is None else auto_scan_enabled
        new_max = current["max_dedicated_channels"] if max_dedicated_channels is None else max_dedicated_channels
        new_map = current["taxonomy_map"] if taxonomy_map is None else taxonomy_map
        new_digest = (
            current["daily_digest_channel_id"]
            if daily_digest_channel_id is None
            else daily_digest_channel_id
        )
        await self.conn.execute(
            """
            UPDATE guild_config
            SET auto_scan_enabled = ?,
                max_dedicated_channels = ?,
                taxonomy_map_json = ?,
                daily_digest_channel_id = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE guild_id = ?
            """,
            (int(new_auto), int(new_max), json.dumps(new_map), new_digest, str(guild_id)),
        )
        await self.conn.commit()
        return await self.get_guild_config(guild_id)

    async def get_publication(
        self, novel_id: int, guild_id: str, channel_id: str, publication_type: str
    ) -> Optional[Dict[str, Any]]:
        cur = await self.conn.execute(
            """
            SELECT * FROM discord_publications
            WHERE novel_id = ? AND guild_id = ? AND channel_id = ? AND publication_type = ?
            """,
            (novel_id, str(guild_id), str(channel_id), publication_type),
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def upsert_publication(
        self,
        novel_id: int,
        guild_id: str,
        channel_id: str,
        message_id: str,
        publication_type: str,
        payload_hash: str,
        thread_id: Optional[str] = None,
    ) -> None:
        await self.conn.execute(
            """
            INSERT INTO discord_publications (
                novel_id, guild_id, channel_id, thread_id, message_id, publication_type, payload_hash, last_synced_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(novel_id, guild_id, channel_id, publication_type) DO UPDATE SET
                thread_id = excluded.thread_id,
                message_id = excluded.message_id,
                payload_hash = excluded.payload_hash,
                last_synced_at = CURRENT_TIMESTAMP
            """,
            (novel_id, str(guild_id), str(channel_id), thread_id, str(message_id), publication_type, payload_hash),
        )
        await self.conn.commit()

    async def create_job(
        self, guild_id: Optional[str], job_type: str, target_id: Optional[str] = None
    ) -> int:
        cur = await self.conn.execute(
            """
            INSERT INTO background_jobs (guild_id, job_type, status, target_id)
            VALUES (?, ?, ?, ?)
            """,
            (str(guild_id) if guild_id else None, job_type, JobStatus.RUNNING.value, target_id),
        )
        await self.conn.commit()
        return int(cur.lastrowid)

    async def update_job(
        self,
        job_id: int,
        status: Optional[str] = None,
        items_processed: Optional[int] = None,
        items_total: Optional[int] = None,
        checkpoint_cursor: Optional[str] = None,
        error_log: Optional[str] = None,
    ) -> None:
        fields: List[str] = []
        vals: List[Any] = []
        if status is not None:
            fields.append("status = ?")
            vals.append(status)
            if status in {JobStatus.COMPLETED.value, JobStatus.FAILED.value}:
                fields.append("finished_at = CURRENT_TIMESTAMP")
        if items_processed is not None:
            fields.append("items_processed = ?")
            vals.append(items_processed)
        if items_total is not None:
            fields.append("items_total = ?")
            vals.append(items_total)
        if checkpoint_cursor is not None:
            fields.append("checkpoint_cursor = ?")
            vals.append(checkpoint_cursor)
        if error_log is not None:
            fields.append("error_log = ?")
            vals.append(error_log)
        if not fields:
            return
        vals.append(job_id)
        await self.conn.execute(
            f"UPDATE background_jobs SET {', '.join(fields)} WHERE id = ?",
            tuple(vals),
        )
        await self.conn.commit()

    async def list_recent_jobs(self, limit: int = 25) -> List[Dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM background_jobs ORDER BY id DESC LIMIT ?", (limit,)
        )
        return [dict(r) for r in await cur.fetchall()]

    async def log_audit(
        self,
        actor_type: str,
        actor_id: str,
        action: str,
        entity_type: str,
        entity_id: str,
        diff: Optional[Dict[str, Any]] = None,
        guild_id: Optional[str] = None,
    ) -> None:
        await self.conn.execute(
            """
            INSERT INTO audit_logs (guild_id, actor_type, actor_id, action, entity_type, entity_id, diff_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(guild_id) if guild_id else None,
                actor_type,
                str(actor_id),
                action,
                entity_type,
                str(entity_id),
                json.dumps(diff, default=str) if diff else None,
            ),
        )
        await self.conn.commit()

    async def list_audit_logs(self, limit: int = 50) -> List[Dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?", (limit,)
        )
        return [dict(r) for r in await cur.fetchall()]

    # -------------------------------------------------------------------------
    # Analytics & Verified Hot Backup
    # -------------------------------------------------------------------------

    async def get_analytics_summary(self) -> Dict[str, Any]:
        total_cur = await self.conn.execute("SELECT COUNT(*) AS c FROM novels")
        total_novels = int((await total_cur.fetchone())["c"])

        status_cur = await self.conn.execute(
            "SELECT reading_status, COUNT(*) AS c FROM novels GROUP BY reading_status"
        )
        by_status = {r["reading_status"]: int(r["c"]) for r in await status_cur.fetchall()}

        rating_cur = await self.conn.execute(
            "SELECT content_rating, COUNT(*) AS c FROM novels GROUP BY content_rating"
        )
        by_rating = {r["content_rating"]: int(r["c"]) for r in await rating_cur.fetchall()}

        tag_cur = await self.conn.execute(
            """
            SELECT t.name, t.tag_type, COUNT(nt.novel_id) AS c
            FROM tags t
            LEFT JOIN novel_tags nt ON nt.tag_id = t.id
            GROUP BY t.id
            ORDER BY c DESC, t.name ASC
            """
        )
        by_tags = [dict(r) for r in await tag_cur.fetchall()]

        domain_cur = await self.conn.execute(
            """
            SELECT domain, COUNT(*) AS c,
                   SUM(CASE WHEN http_status >= 400 THEN 1 ELSE 0 END) AS broken
            FROM novel_mirrors
            GROUP BY domain
            ORDER BY c DESC
            LIMIT 15
            """
        )
        by_domains = [dict(r) for r in await domain_cur.fetchall()]

        fav_cur = await self.conn.execute("SELECT COUNT(*) AS c FROM novels WHERE is_favorite = 1")
        favorites_count = int((await fav_cur.fetchone())["c"])

        rev_cur = await self.conn.execute("SELECT COUNT(*) AS c FROM novels WHERE needs_review = 1")
        review_count = int((await rev_cur.fetchone())["c"])

        broken_cur = await self.conn.execute(
            "SELECT COUNT(*) AS c FROM novel_mirrors WHERE http_status >= 400"
        )
        broken_links = int((await broken_cur.fetchone())["c"])

        classified_count = sum(
            count for st, count in by_status.items() if st != ReadingStatus.UNCLASSIFIED.value
        )

        return {
            "total_novels": total_novels,
            "classified_novels": classified_count,
            "favorites_count": favorites_count,
            "needs_review_count": review_count,
            "broken_links_count": broken_links,
            "by_status": by_status,
            "by_rating": by_rating,
            "by_tags": by_tags,
            "by_domains": by_domains,
        }

    def create_backup_snapshot(self, backup_dir: str = "backups", retention_days: int = 7) -> str:
        """Create a consistent hot SQLite backup snapshot, verify integrity, and prune old backups."""
        Path(backup_dir).mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        dest_path = os.path.join(backup_dir, f"celestial_archive_{stamp}.db")

        src = sqlite3.connect(self.db_path)
        dst = sqlite3.connect(dest_path)
        try:
            src.backup(dst)
            check = dst.execute("PRAGMA integrity_check;").fetchone()
            if not check or str(check[0]).lower() != "ok":
                raise RuntimeError(f"Backup integrity check failed: {check}")
        finally:
            dst.close()
            src.close()

        snapshots = sorted(Path(backup_dir).glob("celestial_archive_*.db"), reverse=True)
        for old_file in snapshots[retention_days:]:
            old_file.unlink(missing_ok=True)

        return dest_path