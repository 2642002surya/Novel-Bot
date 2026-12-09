from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Dict, List, Optional, Set, Tuple

import discord
from discord import app_commands
from discord.ext import commands, tasks

from cogs.duplicate_sweeper import (
    DuplicateMessageItem,
    PaginatedNovelClusterView,
    TriageDecisionView,
)
from config.logging_config import set_log_context
from core.models import (
    BRAND_COLORS,
    ContentRating,
    GENRE_LIST,
    JobStatus,
    NovelRecord,
    ReadingStatus,
    THEME_LIST,
)
from core.presentation.embeds import build_error_embed, build_triage_comparison_embed
from core.scanner_ui import (
    LiveScanControlView,
    ScanTelemetry,
    build_scan_progress_embed,
)
from core.utils import (
    are_slugs_matching,
    canonicalize_novel_url,
    extract_urls,
    is_allowed_novel_domain,
    is_channel_named_after_novel,
    is_protected_discord_channel,
    slug_to_title,
)

if TYPE_CHECKING:
    from bot import CelestialArchiveBot

logger = logging.getLogger("celestial.scanner")

ALLOWED_SCAN_CHANNEL_IDS: Set[int] = {
    1519518406796120145,
    1519515966801969222,
    1519518187568496650,
    1498534050241974362,
    1578780743146930358,
    1578781250569773128,
    1578782373141680318,
    1578782729435349163,
    1578783355288428574,
}

ALLOWED_SCAN_CATEGORY_IDS: Set[int] = {
    1036624579097018430,
    1509112455245332611,
    1033043700143632444,
    1459098347133730857,
    1459098168703717386,
    1459096202439168094,
    896762546713919531,
    1014412960896135180,
    1494646964258603138,
}

IGNORED_CHANNEL_NAMES: Set[str] = {
    "links",
    "link",
    "bot-commands",
    "scan-reports",
    "build-reports",
    "audit-log",
    "updates",
}

ALLOWED_GENERAL_CHANNELS: Set[str] = {"normal-novels", "rich-novels", "smut-novels"}

GENERIC_CHANNEL_KEYWORDS = {
    "completed",
    "to-read",
    "toread",
    "in-queue",
    "queue",
    "reading",
    "daily",
    "updates",
    "recommendations",
    "general",
    "chat",
    "links",
    "romance",
    "cultivation",
    "harem",
    "system",
    "rich",
    "wealth",
    "fantasy",
    "action",
    "lst",
    "long-novels",
}


@dataclass
class IngestionTask:
    raw_url: str
    guild_id: Optional[int]
    channel_id: Optional[int]
    channel_name: Optional[str]
    message_id: Optional[str]
    user_id: Optional[str]
    react_message: Optional[discord.Message] = None
    inferred_status: Optional[str] = None
    inferred_rating: Optional[str] = None
    inferred_favorite: bool = False
    inferred_genres: Optional[List[str]] = None
    inferred_themes: Optional[List[str]] = None
    channel_title_hint: Optional[str] = None


class NovelScannerCog(commands.Cog):
    """
    Allow-list scoped URL ingestion queue, live interactive channel/server scanner
    with real-time progress embeds, duplicate cross-post sweep, and 24h catch-up.
    """

    def __init__(self, bot: CelestialArchiveBot) -> None:
        self.bot = bot
        self._queue: asyncio.Queue[IngestionTask] = asyncio.Queue()
        self._in_flight_urls: Set[str] = set()
        self._guild_scan_locks: Dict[int, asyncio.Lock] = {}
        self.active_telemetry: Dict[int, ScanTelemetry] = {}
        self._worker_task: Optional[asyncio.Task] = None

    def _get_guild_lock(self, guild_id: int) -> asyncio.Lock:
        if guild_id not in self._guild_scan_locks:
            self._guild_scan_locks[guild_id] = asyncio.Lock()
        return self._guild_scan_locks[guild_id]

    @staticmethod
    def _get_dashboard_url() -> Optional[str]:
        return os.getenv("DASHBOARD_PUBLIC_URL", "").strip() or None

    def _is_channel_scannable(self, channel: discord.abc.GuildChannel, ignored_ch_ids: Set[str]) -> bool:
        if not isinstance(channel, discord.TextChannel):
            return False
        if str(channel.id) in ignored_ch_ids:
            return False

        clean_name = re.sub(r"^[^a-zA-Z0-9]+", "", channel.name.lower()).strip()
        if clean_name in IGNORED_CHANNEL_NAMES or channel.name.lower() in IGNORED_CHANNEL_NAMES:
            return False

        if channel.category and channel.category.name.strip().lower() == "general":
            if clean_name not in ALLOWED_GENERAL_CHANNELS:
                return False

        in_allowed_channel = channel.id in ALLOWED_SCAN_CHANNEL_IDS
        in_allowed_category = (
            channel.category_id is not None and channel.category_id in ALLOWED_SCAN_CATEGORY_IDS
        )
        return in_allowed_channel or in_allowed_category

    def _infer_channel_context(
        self, channel: discord.TextChannel
    ) -> Tuple[Optional[str], Optional[str], bool, List[str], List[str], Optional[str]]:
        cat_name = channel.category.name.lower() if channel.category else ""
        ch_name = channel.name.lower()
        combined = f"{cat_name} {ch_name}"

        inferred_status: Optional[str] = None
        inferred_rating: Optional[str] = None
        inferred_favorite: bool = False

        if "completed" in combined:
            inferred_status = ReadingStatus.COMPLETED.value
        elif any(k in combined for k in ("to-read", "to read", "in queue", "in-queue", "planned")):
            inferred_status = ReadingStatus.PLANNED.value
        elif "on-hold" in combined or "on hold" in combined:
            inferred_status = ReadingStatus.ON_HOLD.value
        elif "dropped" in combined:
            inferred_status = ReadingStatus.DROPPED.value
        elif any(k in combined for k in ("reading", "daily update", "daily-update")):
            inferred_status = ReadingStatus.READING.value

        if any(k in combined for k in ("lst", "smut", "r-18", "r18")):
            inferred_rating = ContentRating.MATURE.value
            inferred_status = inferred_status or ReadingStatus.READING.value
        if "long novels" in combined or "long-novels" in combined:
            inferred_favorite = True

        inferred_genres = [g for g in GENRE_LIST if g.lower() in combined]
        inferred_themes = [t for t in THEME_LIST if t.lower() in combined]
        if any(k in combined for k in ("rich", "wealth", "billionaire", "tycoon")):
            if "Wealth Protagonist" not in inferred_themes:
                inferred_themes.append("Wealth Protagonist")

        title_hint: Optional[str] = None
        clean_slug = re.sub(r"^[^a-zA-Z0-9]+", "", ch_name).strip("-")
        if clean_slug and not any(kw in clean_slug for kw in GENERIC_CHANNEL_KEYWORDS):
            if "reading" in cat_name or channel.id in ALLOWED_SCAN_CHANNEL_IDS:
                title_hint = slug_to_title(clean_slug)
                if inferred_status is None and "reading" in cat_name:
                    inferred_status = ReadingStatus.READING.value

        return (
            inferred_status,
            inferred_rating,
            inferred_favorite,
            inferred_genres,
            inferred_themes,
            title_hint,
        )

    async def cog_load(self) -> None:
        self._worker_task = asyncio.create_task(self._ingestion_worker())
        self.daily_server_catchup_loop.start()

    async def cog_unload(self) -> None:
        self.daily_server_catchup_loop.cancel()
        if self._worker_task:
            self._worker_task.cancel()

    # -------------------------------------------------------------------------
    # Live Message Listener & Worker
    # -------------------------------------------------------------------------

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or not message.guild:
            return
        if not message.content or "http" not in message.content.lower():
            return

        cfg = await self.bot.db.get_guild_config(str(message.guild.id))
        if not cfg.get("auto_scan_enabled", True):
            return

        t_map = cfg.get("taxonomy_map", {})
        ignored_ch_ids = {
            str(v)
            for k, v in t_map.items()
            if k in ("scan_reports", "build_reports", "audit_log", "needs_review", "master_index", "updates")
        }

        if not self._is_channel_scannable(message.channel, ignored_ch_ids):
            return

        urls = extract_urls(message.content)
        if not urls:
            return

        assert isinstance(message.channel, discord.TextChannel)
        ignored_slugs = await self.bot.db.get_ignored_novel_slugs(str(message.guild.id))
        (
            inf_status,
            inf_rating,
            inf_fav,
            inf_genres,
            inf_themes,
            title_hint,
        ) = self._infer_channel_context(message.channel)

        for raw_url in urls:
            parsed = canonicalize_novel_url(raw_url)
            if not parsed or not is_allowed_novel_domain(parsed.domain):
                continue
            if any(are_slugs_matching(parsed.extracted_slug, ig) for ig in ignored_slugs):
                continue

            existing = await self.bot.db.get_novel_by_canonical_url(parsed.canonical_url)
            if existing:
                if parsed.detected_chapter and parsed.detected_chapter > existing.latest_chapter and existing.id is not None:
                    await self.bot.db.update_novel(
                        existing.id,
                        {
                            "latest_chapter": parsed.detected_chapter,
                            "last_notified_chapter": max(
                                existing.last_notified_chapter, parsed.detected_chapter
                            ),
                        },
                    )
                try:
                    await message.add_reaction("🔗")
                except discord.HTTPException:
                    pass
                continue

            if parsed.canonical_url in self._in_flight_urls:
                continue

            self._in_flight_urls.add(parsed.canonical_url)
            await self._queue.put(
                IngestionTask(
                    raw_url=raw_url,
                    guild_id=message.guild.id,
                    channel_id=message.channel.id,
                    channel_name=message.channel.name,
                    message_id=str(message.id),
                    user_id=str(message.author.id),
                    react_message=message,
                    inferred_status=inf_status,
                    inferred_rating=inf_rating,
                    inferred_favorite=inf_fav,
                    inferred_genres=inf_genres,
                    inferred_themes=inf_themes,
                    channel_title_hint=title_hint,
                )
            )

    async def _ingestion_worker(self) -> None:
        while True:
            task = await self._queue.get()
            parsed = canonicalize_novel_url(task.raw_url)
            set_log_context(guild_id=task.guild_id or "-", correlation_id=task.message_id or "-")
            try:
                if parsed:
                    await self.process_single_url(
                        raw_url=task.raw_url,
                        guild_id=task.guild_id,
                        message_id=task.message_id,
                        user_id=task.user_id,
                        channel_name=task.channel_name,
                        react_message=task.react_message,
                        inferred_status=task.inferred_status,
                        inferred_rating=task.inferred_rating,
                        inferred_favorite=task.inferred_favorite,
                        inferred_genres=task.inferred_genres,
                        inferred_themes=task.inferred_themes,
                        channel_title_hint=task.channel_title_hint,
                    )
            except Exception as exc:
                logger.exception("Ingestion worker error for %s: %s", task.raw_url, exc)
            finally:
                if parsed:
                    self._in_flight_urls.discard(parsed.canonical_url)
                self._queue.task_done()

    async def process_single_url(
        self,
        raw_url: str,
        guild_id: Optional[int] = None,
        message_id: Optional[str] = None,
        user_id: Optional[str] = None,
        channel_name: Optional[str] = None,
        react_message: Optional[discord.Message] = None,
        inferred_status: Optional[str] = None,
        inferred_rating: Optional[str] = None,
        inferred_favorite: bool = False,
        inferred_genres: Optional[List[str]] = None,
        inferred_themes: Optional[List[str]] = None,
        channel_title_hint: Optional[str] = None,
        telemetry: Optional[ScanTelemetry] = None,
    ) -> Optional[NovelRecord]:
        parsed = canonicalize_novel_url(raw_url)
        if not parsed:
            if telemetry:
                telemetry.unsupported_skipped += 1
            return None

        if not is_allowed_novel_domain(parsed.domain):
            if telemetry:
                telemetry.unsupported_skipped += 1
            return None

        if guild_id:
            ignored_slugs = await self.bot.db.get_ignored_novel_slugs(str(guild_id))
            if any(are_slugs_matching(parsed.extracted_slug, ig) for ig in ignored_slugs):
                if telemetry:
                    telemetry.ignored_skipped += 1
                return None

        existing = await self.bot.db.get_novel_by_canonical_url(parsed.canonical_url)
        if existing:
            if telemetry:
                telemetry.duplicates_skipped += 1
                telemetry.current_novel_title = existing.title
                telemetry.current_novel_domain = parsed.domain
            return existing

        try:
            scraped = await self.bot.metadata.fetch(raw_url)
        except Exception as exc:
            logger.warning("Metadata exception for %s: %s", raw_url, exc)
            if telemetry:
                telemetry.failed_urls += 1
            return None

        effective_title = scraped.title or channel_title_hint or parsed.inferred_title
        effective_chapter = max(scraped.latest_chapter, parsed.detected_chapter or 0)

        if telemetry:
            telemetry.current_novel_title = effective_title
            telemetry.current_novel_domain = parsed.domain

        resolution = await self.bot.matcher.resolve(
            parsed_url=parsed,
            scraped_title=scraped.title or channel_title_hint,
            scraped_author=scraped.author,
            scraped_aliases=scraped.aliases,
        )

        if resolution.action in ("EXACT_URL", "AUTO_ATTACH") and resolution.novel is not None and resolution.novel.id is not None:
            await self.bot.db.attach_mirror(
                novel_id=resolution.novel.id,
                domain=parsed.domain,
                canonical_url=parsed.canonical_url,
                raw_url=raw_url,
                chapter_count=effective_chapter,
                discovered_by_user_id=user_id,
                discovered_in_message_id=message_id,
                discovered_in_channel_name=channel_name,
            )
            if telemetry:
                telemetry.mirrors_attached += 1
            if scraped.title and scraped.title != resolution.novel.title:
                await self.bot.db.add_alias(resolution.novel.id, scraped.title, source="scraper")
            backfill: Dict[str, object] = {}
            if not resolution.novel.synopsis and scraped.synopsis:
                backfill["synopsis"] = scraped.synopsis
            if not resolution.novel.cover_url and scraped.cover_url:
                backfill["cover_url"] = scraped.cover_url
            if not resolution.novel.author and scraped.author:
                backfill["author"] = scraped.author
            if backfill:
                await self.bot.db.update_novel(resolution.novel.id, backfill)

            updated_novel = await self.bot.db.get_novel_by_id(resolution.novel.id)
            if updated_novel and guild_id:
                await self.bot.publisher.sync_novel_to_guild(guild_id, updated_novel)
            if react_message:
                try:
                    await react_message.add_reaction("🔗")
                except discord.HTTPException:
                    pass
            return updated_novel

        needs_review = resolution.action == "NEEDS_REVIEW"
        review_reason = resolution.reason if needs_review else None

        merged_genres = sorted(set((scraped.genres or []) + (inferred_genres or [])))
        merged_themes = sorted(set((scraped.themes or []) + (inferred_themes or [])))
        aliases_to_add = [
            a for a in {parsed.inferred_title, channel_title_hint}
            if a and a != effective_title
        ]

        created = await self.bot.db.create_novel(
            title=effective_title,
            canonical_url=parsed.canonical_url,
            raw_url=raw_url,
            domain=parsed.domain,
            author=scraped.author,
            synopsis=scraped.synopsis,
            cover_url=scraped.cover_url,
            origin_language=scraped.origin_language,
            reading_status=inferred_status or ReadingStatus.UNCLASSIFIED.value,
            content_rating=inferred_rating or ContentRating.GENERAL.value,
            latest_chapter=effective_chapter,
            is_favorite=inferred_favorite,
            needs_review=needs_review,
            review_reason=review_reason,
            genres=merged_genres,
            themes=merged_themes,
            aliases=aliases_to_add,
            discovered_by_user_id=user_id,
            discovered_in_message_id=message_id,
            discovered_in_channel_name=channel_name,
        )
        if telemetry:
            telemetry.novels_created += 1

        if guild_id:
            await self.bot.publisher.sync_novel_to_guild(guild_id, created)

            if needs_review and resolution.candidates and created.id is not None:
                top_cand = resolution.candidates[0]
                is_ignored = await self.bot.db.is_pair_ignored(created.id, top_cand.novel_id)
                if not is_ignored:
                    await self._post_triage_card(
                        guild_id,
                        created,
                        top_cand.novel_id,
                        top_cand.title,
                        top_cand.score,
                        top_cand.reason,
                    )

        if react_message:
            try:
                await react_message.add_reaction("🆕" if not needs_review else "🧐")
            except discord.HTTPException:
                pass

        return created

    async def _post_triage_card(
        self,
        guild_id: int,
        new_novel: NovelRecord,
        candidate_id: int,
        candidate_title: str,
        score: float,
        reason: str,
    ) -> None:
        if new_novel.id is None:
            return
        guild = self.bot.get_guild(guild_id)
        if not guild:
            return
        cfg = await self.bot.db.get_guild_config(str(guild_id))
        review_ch_id = cfg.get("taxonomy_map", {}).get("needs_review")
        if not review_ch_id:
            return
        channel = guild.get_channel(int(review_ch_id))
        if not isinstance(channel, discord.TextChannel):
            return

        existing_candidate = await self.bot.db.get_novel_by_id(candidate_id)
        embed = build_triage_comparison_embed(
            new_novel=new_novel,
            candidate_id=candidate_id,
            candidate_title=candidate_title,
            score=score,
            reason=reason,
            existing_novel=existing_candidate,
        )
        view = TriageDecisionView(self.bot, source_novel_id=new_novel.id, target_novel_id=candidate_id)
        try:
            await channel.send(embed=embed, view=view)
        except discord.HTTPException:
            pass

    @staticmethod
    async def _safe_edit_progress(
        msg: Optional[discord.Message],
        telemetry: ScanTelemetry,
        view: Optional[discord.ui.View],
    ) -> None:
        if msg is None:
            return
        try:
            await msg.edit(embed=build_scan_progress_embed(telemetry), view=view)
        except discord.HTTPException:
            pass

    # -------------------------------------------------------------------------
    # /scan Command Group
    # -------------------------------------------------------------------------

    scan_group = app_commands.Group(
        name="scan",
        description="Live interactive channel/server scanning, duplicate sweeps, and batch URL ingestion",
    )

    @scan_group.command(name="channel", description="Scan a text channel with a live in-channel progress dashboard")
    @app_commands.checks.has_permissions(manage_messages=True)
    @app_commands.describe(
        channel="Target text channel (defaults to current channel)",
        full_rescan="Ignore saved checkpoint and scan from the beginning",
    )
    async def scan_channel(
        self,
        interaction: discord.Interaction,
        channel: Optional[discord.TextChannel] = None,
        full_rescan: bool = False,
    ) -> None:
        if not interaction.guild:
            await interaction.response.send_message("Run this command inside a server.", ephemeral=True)
            return

        target_channel = channel or (
            interaction.channel if isinstance(interaction.channel, discord.TextChannel) else None
        )
        if target_channel is None:
            await interaction.response.send_message("Please select a standard text channel.", ephemeral=True)
            return

        lock = self._get_guild_lock(interaction.guild.id)
        if lock.locked():
            existing_tel = self.active_telemetry.get(interaction.guild.id)
            if existing_tel and existing_tel.status == "RUNNING":
                view = LiveScanControlView(self, interaction.guild.id, self._get_dashboard_url())
                await interaction.response.send_message(
                    embed=build_scan_progress_embed(existing_tel), view=view
                )
            else:
                await interaction.response.send_message("⏳ A scan is currently initializing...", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=False)
        initial_msg = await interaction.followup.send(
            embed=discord.Embed(
                title="🌌 Initializing Channel Scan...",
                description=f"Preparing to scan {target_channel.mention}...",
                color=BRAND_COLORS["violet"],
            ),
            wait=True,
        )
        asyncio.create_task(
            self._run_channel_scan_job(
                interaction.guild, target_channel, full_rescan, str(interaction.user.id), initial_msg
            )
        )

    async def _run_channel_scan_job(
        self,
        guild: discord.Guild,
        channel: discord.TextChannel,
        full_rescan: bool,
        actor_id: str,
        live_msg: Optional[discord.Message] = None,
    ) -> None:
        lock = self._get_guild_lock(guild.id)
        async with lock:
            job_id = await self.bot.db.create_job(
                guild_id=str(guild.id),
                job_type="channel_scan",
                target_id=str(channel.id),
            )
            set_log_context(guild_id=guild.id, job_id=job_id)

            telemetry = ScanTelemetry(
                job_id=job_id,
                guild_id=guild.id,
                guild_name=guild.name,
                scan_type="channel_scan",
                actor_id=actor_id,
                total_channels=1,
                channels_done=0,
                current_phase="Reading channel history",
                current_category=channel.category.name if channel.category else "Uncategorized",
                current_channel_id=channel.id,
                current_channel_name=channel.name,
            )
            self.active_telemetry[guild.id] = telemetry
            control_view = LiveScanControlView(self, guild.id, self._get_dashboard_url())

            await self._safe_edit_progress(live_msg, telemetry, control_view)

            checkpoint_id = None if full_rescan else await self.bot.db.get_scan_checkpoint(
                str(guild.id), str(channel.id)
            )
            after_obj = discord.Object(id=int(checkpoint_id)) if checkpoint_id else None
            (
                inf_status,
                inf_rating,
                inf_fav,
                inf_genres,
                inf_themes,
                title_hint,
            ) = self._infer_channel_context(channel)

            latest_msg_id: Optional[str] = checkpoint_id
            last_ui_refresh = time.monotonic()

            try:
                async for msg in channel.history(limit=None, after=after_obj, oldest_first=True):
                    if telemetry.cancel_requested:
                        break
                    telemetry.messages_read += 1
                    latest_msg_id = str(msg.id)

                    now = time.monotonic()
                    if live_msg and (now - last_ui_refresh >= 2.5):
                        last_ui_refresh = now
                        await self._safe_edit_progress(live_msg, telemetry, control_view)

                    if msg.author.bot or not msg.content:
                        continue
                    for raw_url in extract_urls(msg.content):
                        if telemetry.cancel_requested:
                            break
                        parsed = canonicalize_novel_url(raw_url)
                        if not parsed or not is_allowed_novel_domain(parsed.domain):
                            telemetry.unsupported_skipped += 1
                            continue
                        telemetry.urls_processed += 1
                        telemetry.current_phase = "Enriching & matching URLs"
                        await self.process_single_url(
                            raw_url=raw_url,
                            guild_id=guild.id,
                            message_id=str(msg.id),
                            user_id=str(msg.author.id),
                            channel_name=channel.name,
                            inferred_status=inf_status,
                            inferred_rating=inf_rating,
                            inferred_favorite=inf_fav,
                            inferred_genres=inf_genres,
                            inferred_themes=inf_themes,
                            channel_title_hint=title_hint,
                            telemetry=telemetry,
                        )
                        telemetry.current_phase = "Reading channel history"

                    if telemetry.messages_read % 100 == 0 and latest_msg_id:
                        await self.bot.db.set_scan_checkpoint(str(guild.id), str(channel.id), latest_msg_id)
                        await self.bot.db.update_job(
                            job_id,
                            items_processed=telemetry.messages_read,
                            checkpoint_cursor=latest_msg_id,
                        )

                if latest_msg_id:
                    await self.bot.db.set_scan_checkpoint(str(guild.id), str(channel.id), latest_msg_id)

                telemetry.channels_done = 1
                telemetry.finished_at = time.monotonic()
                if not telemetry.cancel_requested:
                    telemetry.status = "COMPLETED"
                    telemetry.current_phase = "Completed"

                await self.bot.db.update_job(
                    job_id,
                    status=JobStatus.COMPLETED.value,
                    items_processed=telemetry.messages_read,
                    items_total=telemetry.messages_read,
                    checkpoint_cursor=latest_msg_id,
                )

                for child in control_view.children:
                    if isinstance(child, discord.ui.Button) and child.style != discord.ButtonStyle.link:
                        child.disabled = True
                await self._safe_edit_progress(live_msg, telemetry, control_view)

                await self.bot.publisher.post_to_log_channel(
                    guild.id, "scan_reports", build_scan_progress_embed(telemetry)
                )
            except Exception as exc:
                logger.exception("Channel scan job #%d failed: %s", job_id, exc)
                telemetry.status = "FAILED"
                telemetry.current_phase = "Failed"
                telemetry.error_message = str(exc)
                telemetry.finished_at = time.monotonic()
                await self._safe_edit_progress(live_msg, telemetry, None)
                await self.bot.db.update_job(
                    job_id,
                    status=JobStatus.FAILED.value,
                    items_processed=telemetry.messages_read,
                    error_log=str(exc),
                )

    @scan_group.command(name="server", description="Scan all allowed channels with a live interactive progress dashboard")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(
        full_rescan="Ignore saved checkpoints and scan allowed channels from the very beginning",
    )
    async def scan_server(
        self,
        interaction: discord.Interaction,
        full_rescan: bool = False,
    ) -> None:
        if not interaction.guild:
            await interaction.response.send_message("Run this command inside a server.", ephemeral=True)
            return

        lock = self._get_guild_lock(interaction.guild.id)
        if lock.locked():
            existing_tel = self.active_telemetry.get(interaction.guild.id)
            if existing_tel and existing_tel.status == "RUNNING":
                view = LiveScanControlView(self, interaction.guild.id, self._get_dashboard_url())
                await interaction.response.send_message(
                    content="📡 **Attached to active server scan:**",
                    embed=build_scan_progress_embed(existing_tel),
                    view=view,
                )
            else:
                await interaction.response.send_message("⏳ A scan is currently initializing...", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=False)
        initial_msg = await interaction.followup.send(
            embed=discord.Embed(
                title="🌌 Initializing Full Server Archive Scan...",
                description=f"Discovering allow-listed channels in **{interaction.guild.name}**...",
                color=BRAND_COLORS["violet"],
            ),
            wait=True,
        )
        asyncio.create_task(
            self._run_server_scan_job(
                interaction.guild, full_rescan, str(interaction.user.id), initial_msg
            )
        )

    async def _run_server_scan_job(
        self,
        guild: discord.Guild,
        full_rescan: bool,
        actor_id: str,
        live_msg: Optional[discord.Message] = None,
    ) -> None:
        lock = self._get_guild_lock(guild.id)
        async with lock:
            job_id = await self.bot.db.create_job(
                guild_id=str(guild.id),
                job_type="server_scan",
                target_id=str(guild.id),
            )
            set_log_context(guild_id=guild.id, job_id=job_id)

            cfg = await self.bot.db.get_guild_config(str(guild.id))
            t_map = cfg.get("taxonomy_map", {})
            ignored_ch_ids = {
                str(v)
                for k, v in t_map.items()
                if k in ("scan_reports", "build_reports", "audit_log", "needs_review", "master_index", "updates")
            }

            scannable_channels = [
                ch
                for ch in guild.text_channels
                if self._is_channel_scannable(ch, ignored_ch_ids)
                and ch.permissions_for(guild.me).view_channel
                and ch.permissions_for(guild.me).read_message_history
            ]
            total_channels = len(scannable_channels)

            telemetry = ScanTelemetry(
                job_id=job_id,
                guild_id=guild.id,
                guild_name=guild.name,
                scan_type="server_scan",
                actor_id=actor_id,
                total_channels=total_channels,
                channels_done=0,
                current_phase="Scanning allow-listed channels",
            )
            self.active_telemetry[guild.id] = telemetry
            control_view = LiveScanControlView(self, guild.id, self._get_dashboard_url())

            report_msg: Optional[discord.Message] = None
            scan_report_id = t_map.get("scan_reports")
            if scan_report_id:
                report_ch = guild.get_channel(int(scan_report_id))
                if isinstance(report_ch, discord.TextChannel) and (
                    not live_msg or report_ch.id != live_msg.channel.id
                ):
                    try:
                        report_msg = await report_ch.send(
                            embed=build_scan_progress_embed(telemetry), view=control_view
                        )
                    except discord.HTTPException:
                        report_msg = None

            await self._safe_edit_progress(live_msg, telemetry, control_view)
            last_ui_refresh = time.monotonic()

            async def _push_ui(disable_controls: bool = False) -> None:
                if disable_controls:
                    for child in control_view.children:
                        if isinstance(child, discord.ui.Button) and child.style != discord.ButtonStyle.link:
                            child.disabled = True
                for msg_target in (live_msg, report_msg):
                    await self._safe_edit_progress(msg_target, telemetry, control_view)

            try:
                for idx, channel in enumerate(scannable_channels, start=1):
                    if telemetry.cancel_requested:
                        break

                    telemetry.current_category = channel.category.name if channel.category else "Uncategorized"
                    telemetry.current_channel_id = channel.id
                    telemetry.current_channel_name = channel.name

                    now = time.monotonic()
                    if now - last_ui_refresh >= 2.5:
                        last_ui_refresh = now
                        await _push_ui(disable_controls=False)

                    checkpoint_id = None if full_rescan else await self.bot.db.get_scan_checkpoint(
                        str(guild.id), str(channel.id)
                    )
                    after_obj = discord.Object(id=int(checkpoint_id)) if checkpoint_id else None
                    latest_msg_id: Optional[str] = checkpoint_id
                    (
                        inf_status,
                        inf_rating,
                        inf_fav,
                        inf_genres,
                        inf_themes,
                        title_hint,
                    ) = self._infer_channel_context(channel)

                    try:
                        async for msg in channel.history(limit=None, after=after_obj, oldest_first=True):
                            if telemetry.cancel_requested:
                                break
                            telemetry.messages_read += 1
                            latest_msg_id = str(msg.id)

                            now = time.monotonic()
                            if now - last_ui_refresh >= 2.5:
                                last_ui_refresh = now
                                await _push_ui(disable_controls=False)

                            if msg.author.bot or not msg.content:
                                continue
                            for raw_url in extract_urls(msg.content):
                                if telemetry.cancel_requested:
                                    break
                                parsed = canonicalize_novel_url(raw_url)
                                if not parsed or not is_allowed_novel_domain(parsed.domain):
                                    telemetry.unsupported_skipped += 1
                                    continue
                                telemetry.urls_processed += 1
                                telemetry.current_phase = "Enriching & matching URLs"
                                await self.process_single_url(
                                    raw_url=raw_url,
                                    guild_id=guild.id,
                                    message_id=str(msg.id),
                                    user_id=str(msg.author.id),
                                    channel_name=channel.name,
                                    inferred_status=inf_status,
                                    inferred_rating=inf_rating,
                                    inferred_favorite=inf_fav,
                                    inferred_genres=inf_genres,
                                    inferred_themes=inf_themes,
                                    channel_title_hint=title_hint,
                                    telemetry=telemetry,
                                )
                                telemetry.current_phase = "Scanning allow-listed channels"

                            if telemetry.messages_read % 100 == 0 and latest_msg_id:
                                await self.bot.db.set_scan_checkpoint(str(guild.id), str(channel.id), latest_msg_id)
                                await self.bot.db.update_job(
                                    job_id,
                                    items_processed=telemetry.messages_read,
                                    checkpoint_cursor=f"{channel.id}:{latest_msg_id}",
                                )

                        if latest_msg_id:
                            await self.bot.db.set_scan_checkpoint(str(guild.id), str(channel.id), latest_msg_id)
                    except discord.Forbidden:
                        logger.warning("Skipping unreadable channel #%s during server scan", channel.name)
                    finally:
                        if not telemetry.cancel_requested:
                            telemetry.channels_done = idx

                telemetry.finished_at = time.monotonic()
                if not telemetry.cancel_requested:
                    telemetry.status = "COMPLETED"
                    telemetry.current_phase = "Completed"

                await self.bot.db.update_job(
                    job_id,
                    status=JobStatus.COMPLETED.value,
                    items_processed=telemetry.messages_read,
                    items_total=telemetry.messages_read,
                )
                await _push_ui(disable_controls=True)
            except Exception as exc:
                logger.exception("Full-server scan job #%d failed: %s", job_id, exc)
                telemetry.status = "FAILED"
                telemetry.current_phase = "Failed"
                telemetry.error_message = str(exc)
                telemetry.finished_at = time.monotonic()
                await _push_ui(disable_controls=True)
                await self.bot.db.update_job(
                    job_id,
                    status=JobStatus.FAILED.value,
                    items_processed=telemetry.messages_read,
                    error_log=str(exc),
                )

    @scan_group.command(name="duplicates", description="Find cross-posted duplicate messages and sweep older copies")
    @app_commands.checks.has_permissions(manage_messages=True)
    @app_commands.describe(novel_filter="Optional novel title/slug filter")
    async def scan_duplicates(
        self,
        interaction: discord.Interaction,
        novel_filter: Optional[str] = None,
    ) -> None:
        if not interaction.guild or not isinstance(interaction.channel, discord.TextChannel):
            await interaction.response.send_message("Run this command inside a server text channel.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True)
        guild = interaction.guild
        cfg = await self.bot.db.get_guild_config(str(guild.id))
        t_map = cfg.get("taxonomy_map", {})
        ignored_ch_ids = {
            str(v)
            for k, v in t_map.items()
            if k in ("scan_reports", "build_reports", "audit_log", "needs_review", "master_index", "updates")
        }
        ignored_slugs = await self.bot.db.get_ignored_novel_slugs(str(guild.id))

        scanned_entries: List[Tuple[str, DuplicateMessageItem]] = []
        for ch in guild.text_channels:
            if not self._is_channel_scannable(ch, ignored_ch_ids):
                continue
            perms = ch.permissions_for(guild.me)
            if not (perms.view_channel and perms.read_message_history):
                continue

            try:
                async for msg in ch.history(limit=800):
                    if msg.author.bot or not msg.content:
                        continue
                    for raw_url in extract_urls(msg.content):
                        parsed = canonicalize_novel_url(raw_url)
                        if not parsed or not is_allowed_novel_domain(parsed.domain):
                            continue
                        if any(are_slugs_matching(parsed.extracted_slug, ig) for ig in ignored_slugs):
                            continue
                        if is_channel_named_after_novel(ch.name, parsed.extracted_slug):
                            continue
                        if novel_filter and not are_slugs_matching(novel_filter, parsed.extracted_slug):
                            continue

                        scanned_entries.append(
                            (
                                parsed.extracted_slug,
                                DuplicateMessageItem(
                                    url=raw_url,
                                    message_id=msg.id,
                                    channel_id=ch.id,
                                    channel_name=ch.name,
                                    category_name=ch.category.name if ch.category else None,
                                    is_protected=is_protected_discord_channel(ch),
                                    chapter_num=parsed.detected_chapter or -1,
                                    jump_url=msg.jump_url,
                                    author_id=msg.author.id,
                                    created_at=msg.created_at,
                                ),
                            )
                        )
            except discord.Forbidden:
                continue

        clusters: Dict[str, List[DuplicateMessageItem]] = {}
        for slug, item in scanned_entries:
            matched_key = next((k for k in clusters if are_slugs_matching(k, slug)), None)
            if matched_key:
                clusters[matched_key].append(item)
            else:
                clusters[slug] = [item]

        duplicates = {k: v for k, v in clusters.items() if len(v) >= 2}
        if not duplicates:
            await interaction.followup.send("🎉 Zero cross-posted duplicate messages found!", ephemeral=True)
            return

        await interaction.followup.send(
            f"🔎 Found **{len(duplicates)}** novel series with duplicate cross-posts. Posting interactive sweep cards...",
            ephemeral=True,
        )

        for canonical_slug, records in list(duplicates.items())[:15]:
            title = slug_to_title(canonical_slug)
            view = PaginatedNovelClusterView(
                bot=self.bot,
                canonical_slug=canonical_slug,
                novel_title=title,
                items=records,
                author_id=interaction.user.id,
                guild_id=guild.id,
            )
            await interaction.channel.send(embed=view.create_embed(), view=view)
            await asyncio.sleep(0.4)

    @scan_group.command(name="urls", description="Submit one or more novel URLs directly for ingestion")
    @app_commands.describe(links="Space or newline separated novel URLs")
    async def scan_urls(self, interaction: discord.Interaction, links: str) -> None:
        urls = extract_urls(links)
        if not urls:
            await interaction.response.send_message(
                embed=build_error_embed("No URLs Detected", "No valid HTTP(S) URLs were found in your input."),
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        processed: List[NovelRecord] = []
        rejected_count = 0
        for raw_url in urls[:15]:
            novel = await self.process_single_url(
                raw_url=raw_url,
                guild_id=interaction.guild.id if interaction.guild else None,
                user_id=str(interaction.user.id),
                channel_name=getattr(interaction.channel, "name", None),
            )
            if novel:
                processed.append(novel)
            else:
                rejected_count += 1

        if not processed:
            await interaction.followup.send(
                embed=build_error_embed(
                    "No Links Archived",
                    "None of the provided links were valid, non-ignored, or from allowed novel domains.",
                ),
                ephemeral=True,
            )
            return

        lines = [
            f"• **#{n.id} {n.title}** (`{n.reading_status}` • Ch. {n.latest_chapter})"
            for n in processed
        ]
        embed = discord.Embed(
            title=f"✅ Processed {len(processed)} Novel Link(s)",
            description="\n".join(lines)[:4000],
            color=BRAND_COLORS["gold"],
        )
        if rejected_count:
            embed.set_footer(text=f"{rejected_count} link(s) skipped (ignored or filtered domain)")
        await interaction.followup.send(embed=embed, ephemeral=True)

    @scan_group.command(name="status", description="Show the live scan progress dashboard or recent job history")
    async def scan_status(self, interaction: discord.Interaction) -> None:
        if interaction.guild:
            telemetry = self.active_telemetry.get(interaction.guild.id)
            if telemetry:
                view = LiveScanControlView(self, interaction.guild.id, self._get_dashboard_url())
                if telemetry.status != "RUNNING":
                    for child in view.children:
                        if isinstance(child, discord.ui.Button) and child.style != discord.ButtonStyle.link:
                            child.disabled = True
                await interaction.response.send_message(
                    embed=build_scan_progress_embed(telemetry), view=view
                )
                return

        jobs = await self.bot.db.list_recent_jobs(limit=8)
        if not jobs:
            await interaction.response.send_message("No background jobs recorded yet.", ephemeral=True)
            return
        lines = [
            f"`Job #{j['id']}` **{j['job_type']}** — `{j['status']}` ({j['items_processed']:,} items)"
            for j in jobs
        ]
        embed = discord.Embed(
            title="⚙️ Background Job Queue & History",
            description="\n".join(lines),
            color=BRAND_COLORS["violet"],
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # -------------------------------------------------------------------------
    # Scheduled 24-Hour Catch-Up Server Scan + 2-Pass Pre-Scan Log Purge
    # -------------------------------------------------------------------------

    async def _run_pre_scan_purge(self, guild: discord.Guild) -> int:
        cfg = await self.bot.db.get_guild_config(str(guild.id))
        t_map = cfg.get("taxonomy_map", {})
        log_keys = ("scan_reports", "build_reports", "audit_log")

        target_channels: List[discord.TextChannel] = []
        for key in log_keys:
            ch_id = t_map.get(key)
            if not ch_id:
                continue
            ch = guild.get_channel(int(ch_id))
            if isinstance(ch, discord.TextChannel):
                perms = ch.permissions_for(guild.me)
                if perms.manage_messages and perms.read_message_history:
                    target_channels.append(ch)

        if not target_channels:
            return 0

        total_purged = 0
        for pass_num in (1, 2):
            for ch in target_channels:
                try:
                    deleted = await ch.purge(limit=50, bulk=True)
                    total_purged += len(deleted)
                except discord.HTTPException as exc:
                    logger.warning(
                        "Pre-scan purge pass %d failed in #%s (%s): %s",
                        pass_num,
                        ch.name,
                        guild.name,
                        exc,
                    )
            if pass_num == 1:
                await asyncio.sleep(60)

        return total_purged

    @tasks.loop(hours=24)
    async def daily_server_catchup_loop(self) -> None:
        for guild in self.bot.guilds:
            cfg = await self.bot.db.get_guild_config(str(guild.id))
            if not cfg.get("auto_scan_enabled", True):
                continue
            if self._get_guild_lock(guild.id).locked():
                continue

            try:
                await self._run_pre_scan_purge(guild)
            except Exception as exc:
                logger.exception("Pre-scan purge error for guild %s: %s", guild.name, exc)

            await self._run_server_scan_job(
                guild, full_rescan=False, actor_id="system:24h_catchup"
            )

    @daily_server_catchup_loop.before_loop
    async def before_daily_catchup(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: CelestialArchiveBot) -> None:
    await bot.add_cog(NovelScannerCog(bot))