from __future__ import annotations

import logging
from typing import Any, Dict, Optional

import discord

from core.database import DatabaseManager
from core.models import ContentRating, NovelRecord, ReadingStatus
from core.presentation.embeds import build_novel_embed  # Re-exported for compatibility
from core.utils import compute_payload_hash

logger = logging.getLogger("celestial.publisher")

__all__ = ["build_novel_embed", "DiscordPublisher"]


class DiscordPublisher:
    """
    Idempotent Discord publishing & sync engine.
    Evaluates deterministic routing precedence (including dedicated series channels)
    and uses SHA-256 payload_hash to skip redundant Discord API edits when nothing changed.
    """

    def __init__(self, bot: Any, db: DatabaseManager) -> None:
        self.bot = bot
        self.db = db

    def _compute_novel_hash(self, novel: NovelRecord) -> str:
        canonical_state = {
            "title": novel.title,
            "author": novel.author,
            "synopsis": novel.synopsis,
            "cover_url": novel.cover_url,
            "origin_language": novel.origin_language,
            "reading_status": novel.reading_status,
            "content_rating": novel.content_rating,
            "latest_chapter": novel.latest_chapter,
            "total_chapters": novel.total_chapters,
            "is_favorite": novel.is_favorite,
            "has_dedicated_channel": novel.has_dedicated_channel,
            "track_updates": novel.track_updates,
            "genres": novel.genres,
            "themes": novel.themes,
            "mirrors": [(m.domain, m.canonical_url, m.http_status, m.is_primary) for m in novel.mirrors],
        }
        return compute_payload_hash(canonical_state)

    def determine_target_keys(self, novel: NovelRecord) -> Dict[str, str]:
        """
        Evaluate strict routing precedence:
          1. Safety Gate: Explicit -> isolated solely to explicit_index.
             Mature -> mature_index + master_index (no SFW collection feeds).
          2. Primary Index: master_index for non-Explicit titles.
          3. Status Mirror: planned_to_read, on_hold, dropped, completed_index.
          4. Collections & Favorites: favorite_index + matching SFW collection forums.
        Returns mapping of {channel_key: publication_type}.
        """
        targets: Dict[str, str] = {}

        if novel.content_rating == ContentRating.EXPLICIT.value:
            targets["explicit_index"] = "explicit_index"
            return targets

        targets["master_index"] = "master_index"

        if novel.content_rating == ContentRating.MATURE.value:
            targets["mature_index"] = "mature_index"
            if novel.is_favorite:
                targets["favorite_index"] = "favorite_index"
            return targets

        status_map = {
            ReadingStatus.PLANNED.value: "planned_to_read",
            ReadingStatus.ON_HOLD.value: "on_hold",
            ReadingStatus.DROPPED.value: "dropped",
            ReadingStatus.COMPLETED.value: "completed_index",
        }
        status_key = status_map.get(novel.reading_status)
        if status_key:
            targets[status_key] = "status_feed"

        if novel.is_favorite:
            targets["favorite_index"] = "favorite_index"

        tag_to_channel = {
            "Romance": "col_romance",
            "Cultivation": "col_cultivation",
            "System": "col_system",
            "Harem": "col_harem",
            "Wealth Protagonist": "col_wealth",
        }
        all_tags = set(novel.genres + novel.themes)
        for tag_name, ch_key in tag_to_channel.items():
            if tag_name in all_tags:
                targets[ch_key] = f"collection_{ch_key}"

        return targets

    async def sync_novel_to_guild(self, guild_id: int, novel: NovelRecord) -> int:
        """Upsert a novel across all matching channels (including dedicated channels) in a guild."""
        guild = self.bot.get_guild(guild_id)
        if not guild or novel.id is None:
            return 0

        if (novel.is_favorite or novel.has_dedicated_channel) and hasattr(self.bot, "builder"):
            await self.bot.builder.ensure_dedicated_series_channel(guild, novel)

        cfg = await self.db.get_guild_config(str(guild_id))
        taxonomy_map: Dict[str, str] = cfg.get("taxonomy_map", {})
        if not taxonomy_map:
            return 0

        targets = self.determine_target_keys(novel)
        ded_key = f"series_{novel.id}"
        if ded_key in taxonomy_map:
            targets[ded_key] = "dedicated_series"

        payload_hash = self._compute_novel_hash(novel)
        embed = build_novel_embed(novel)
        mutations = 0

        for channel_key, pub_type in targets.items():
            channel_id_str = taxonomy_map.get(channel_key)
            if not channel_id_str:
                continue
            channel = guild.get_channel(int(channel_id_str))
            if not channel:
                continue

            existing_pub = await self.db.get_publication(
                novel.id, str(guild_id), str(channel.id), pub_type
            )
            if existing_pub and existing_pub["payload_hash"] == payload_hash:
                continue

            try:
                if isinstance(channel, discord.ForumChannel):
                    mutations += await self._upsert_forum_post(
                        guild_id=str(guild_id),
                        channel=channel,
                        novel=novel,
                        embed=embed,
                        pub_type=pub_type,
                        payload_hash=payload_hash,
                        existing_pub=existing_pub,
                    )
                elif isinstance(channel, discord.TextChannel):
                    mutations += await self._upsert_text_post(
                        guild_id=str(guild_id),
                        channel=channel,
                        novel=novel,
                        embed=embed,
                        pub_type=pub_type,
                        payload_hash=payload_hash,
                        existing_pub=existing_pub,
                    )
            except discord.Forbidden:
                logger.warning("Missing permissions to publish novel #%s in #%s", novel.id, channel.name)
            except discord.HTTPException as exc:
                logger.warning("Discord HTTP error publishing novel #%s: %s", novel.id, exc)

        return mutations

    async def _upsert_forum_post(
        self,
        guild_id: str,
        channel: discord.ForumChannel,
        novel: NovelRecord,
        embed: discord.Embed,
        pub_type: str,
        payload_hash: str,
        existing_pub: Optional[Dict[str, Any]],
    ) -> int:
        thread_name = f"{'⭐ ' if novel.is_favorite else ''}{novel.title}"[:100]

        if existing_pub and existing_pub.get("thread_id"):
            thread = channel.get_thread(int(existing_pub["thread_id"]))
            if thread is None:
                try:
                    fetched = await channel.guild.fetch_channel(int(existing_pub["thread_id"]))
                    if isinstance(fetched, discord.Thread):
                        thread = fetched
                except discord.NotFound:
                    thread = None

            if thread is not None:
                if thread.name != thread_name:
                    await thread.edit(name=thread_name)
                try:
                    starter_msg = await thread.fetch_message(int(existing_pub["message_id"]))
                    await starter_msg.edit(embed=embed)
                    await self.db.upsert_publication(
                        novel.id,
                        guild_id,
                        str(channel.id),
                        str(starter_msg.id),
                        pub_type,
                        payload_hash,
                        thread_id=str(thread.id),
                    )
                    return 1
                except discord.NotFound:
                    pass

        created = await channel.create_thread(name=thread_name, embed=embed)
        await self.db.upsert_publication(
            novel.id,
            guild_id,
            str(channel.id),
            str(created.message.id),
            pub_type,
            payload_hash,
            thread_id=str(created.thread.id),
        )
        return 1

    async def _upsert_text_post(
        self,
        guild_id: str,
        channel: discord.TextChannel,
        novel: NovelRecord,
        embed: discord.Embed,
        pub_type: str,
        payload_hash: str,
        existing_pub: Optional[Dict[str, Any]],
    ) -> int:
        if existing_pub and existing_pub.get("message_id"):
            try:
                msg = await channel.fetch_message(int(existing_pub["message_id"]))
                await msg.edit(embed=embed)
                await self.db.upsert_publication(
                    novel.id, guild_id, str(channel.id), str(msg.id), pub_type, payload_hash
                )
                return 1
            except discord.NotFound:
                pass

        sent = await channel.send(embed=embed)
        await self.db.upsert_publication(
            novel.id, guild_id, str(channel.id), str(sent.id), pub_type, payload_hash
        )
        return 1

    async def post_to_log_channel(
        self, guild_id: int, channel_key: str, embed: discord.Embed
    ) -> None:
        """Helper to emit structured operational reports to #scan-reports, #build-reports, or #audit-log."""
        guild = self.bot.get_guild(guild_id)
        if not guild:
            return
        cfg = await self.db.get_guild_config(str(guild_id))
        ch_id = cfg.get("taxonomy_map", {}).get(channel_key)
        if not ch_id:
            return
        channel = guild.get_channel(int(ch_id))
        if isinstance(channel, discord.TextChannel):
            try:
                await channel.send(embed=embed)
            except discord.HTTPException:
                pass