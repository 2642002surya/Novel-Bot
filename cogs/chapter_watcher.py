from __future__ import annotations

import logging
import os
import re
from typing import TYPE_CHECKING, Dict, Optional

import discord
from discord.ext import commands, tasks

from config.logging_config import set_log_context
from core.models import JobStatus, NovelRecord
from core.presentation.embeds import build_chapter_alert_embed

if TYPE_CHECKING:
    from bot import CelestialArchiveBot

logger = logging.getLogger("celestial.watcher")


class ChapterReleaseAlertView(discord.ui.View):
    """Interactive Read & Quick-Track controls attached to #updates chapter release alerts."""

    def __init__(
        self,
        novel: NovelRecord,
        chapter_num: int,
        chapter_url: str,
        bot: Optional[CelestialArchiveBot] = None,
    ) -> None:
        super().__init__(timeout=None)
        self.novel_id = novel.id
        self.novel_title = novel.title
        self.chapter_num = chapter_num
        self.bot = bot

        self.add_item(
            discord.ui.Button(
                label=f"Read Chapter {chapter_num}",
                style=discord.ButtonStyle.link,
                url=chapter_url,
                emoji="📖",
            )
        )

        if self.bot is not None and self.novel_id is not None:
            mark_btn = discord.ui.Button(
                label="Log My Progress",
                style=discord.ButtonStyle.secondary,
                emoji="✅",
            )
            mark_btn.callback = self._mark_read_callback  # type: ignore[method-assign]
            self.add_item(mark_btn)

    async def _mark_read_callback(self, interaction: discord.Interaction) -> None:
        if self.bot is None or self.novel_id is None:
            return
        await self.bot.db.upsert_user_progress(
            user_id=str(interaction.user.id),
            novel_id=self.novel_id,
            last_read_chapter=self.chapter_num,
        )
        await interaction.response.send_message(
            f"✅ Logged **Chapter {self.chapter_num}** of **{self.novel_title}** in your personal reading tracker!",
            ephemeral=True,
        )


class ChapterWatcherCog(commands.Cog):
    """
    Hourly chapter release watcher for novels explicitly marked with track_updates = True.
    Enforces strict once-per-chapter ping deduplication via last_notified_chapter.
    """

    def __init__(self, bot: CelestialArchiveBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        self.hourly_chapter_watch_loop.start()

    async def cog_unload(self) -> None:
        self.hourly_chapter_watch_loop.cancel()

    async def resolve_updates_channel(self, guild: discord.Guild) -> Optional[discord.TextChannel]:
        """Locate or auto-provision the #updates channel in the guild."""
        cfg = await self.bot.db.get_guild_config(str(guild.id))
        t_map: Dict[str, str] = dict(cfg.get("taxonomy_map", {}))

        if "updates" in t_map:
            ch = guild.get_channel(int(t_map["updates"]))
            if isinstance(ch, discord.TextChannel):
                return ch

        for ch in guild.text_channels:
            clean_name = re.sub(r"^[^a-zA-Z0-9]+", "", ch.name.lower()).strip()
            if clean_name == "updates":
                t_map["updates"] = str(ch.id)
                await self.bot.db.update_guild_config(str(guild.id), taxonomy_map=t_map)
                return ch

        if guild.me and guild.me.guild_permissions.manage_channels:
            parent_cat = None
            if "currently_reading" in t_map:
                cat_cand = guild.get_channel(int(t_map["currently_reading"]))
                if isinstance(cat_cand, discord.CategoryChannel):
                    parent_cat = cat_cand
            if parent_cat is None:
                parent_cat = discord.utils.find(
                    lambda c: "currently-reading" in c.name.lower(), guild.categories
                )
            try:
                created = await guild.create_text_channel(
                    name="updates",
                    category=parent_cat,
                    reason="Celestial Archive Pro — Tracked Novel Chapter Alerts",
                )
                t_map["updates"] = str(created.id)
                await self.bot.db.update_guild_config(str(guild.id), taxonomy_map=t_map)
                return created
            except discord.HTTPException as exc:
                logger.warning("Could not create #updates in %s: %s", guild.name, exc)
                return None
        logger.debug("No #updates channel found and lacking Manage Channels in %s", guild.name)
        return None

    async def dispatch_chapter_update_alert(
        self,
        novel: NovelRecord,
        old_chapter: int,
        new_chapter: int,
        chapter_url: str,
        domain: str,
    ) -> None:
        """Post a rich release alert card to #updates and ping the tracking user once per chapter."""
        default_ping_id = os.getenv("UPDATE_ALERT_USER_ID", "").strip()
        target_user_id = novel.notify_user_id or (default_ping_id if default_ping_id else None)
        mention_text = (
            f"🔔 <@{target_user_id}> — **New Chapter Alert!**"
            if target_user_id
            else "🔔 **New Chapter Release Alert!**"
        )

        embed = build_chapter_alert_embed(
            novel=novel,
            old_chapter=old_chapter,
            new_chapter=new_chapter,
            chapter_url=chapter_url,
            domain=domain,
        )
        view = ChapterReleaseAlertView(novel, new_chapter, chapter_url, bot=self.bot)

        for guild in self.bot.guilds:
            updates_ch = await self.resolve_updates_channel(guild)
            if updates_ch:
                try:
                    await updates_ch.send(content=mention_text, embed=embed, view=view)
                except discord.HTTPException as exc:
                    logger.warning(
                        "Failed to post #updates alert for novel #%s in %s: %s",
                        novel.id,
                        guild.name,
                        exc,
                    )

    @tasks.loop(hours=1)
    async def hourly_chapter_watch_loop(self) -> None:
        """
        Check ONLY novels marked with track_updates = True every 1 hour.
        Updates last_notified_chapter immediately so each chapter pings only once.
        """
        tracked_novels = await self.bot.db.list_tracked_novels(limit=250)
        if not tracked_novels:
            return

        job_id = await self.bot.db.create_job(guild_id=None, job_type="tracked_chapter_watch")
        set_log_context(job_id=job_id)
        checked = 0
        releases_found = 0

        try:
            for novel in tracked_novels:
                primary = next(
                    (m for m in novel.mirrors if m.is_primary),
                    novel.mirrors[0] if novel.mirrors else None,
                )
                if not primary:
                    continue

                checked += 1
                meta = await self.bot.metadata.fetch(primary.canonical_url)
                await self.bot.db.conn.execute(
                    "UPDATE novel_mirrors SET http_status = ?, last_checked_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (meta.http_status, primary.id),
                )

                baseline_ch = max(novel.latest_chapter, novel.last_notified_chapter)
                if meta.success and meta.latest_chapter > baseline_ch:
                    releases_found += 1
                    new_ch = meta.latest_chapter
                    read_url = meta.latest_chapter_url or primary.canonical_url

                    await self.bot.db.update_novel(
                        novel.id,
                        {
                            "latest_chapter": new_ch,
                            "last_notified_chapter": new_ch,
                        },
                    )
                    refreshed = await self.bot.db.get_novel_by_id(novel.id)
                    if refreshed:
                        await self.dispatch_chapter_update_alert(
                            novel=refreshed,
                            old_chapter=baseline_ch,
                            new_chapter=new_ch,
                            chapter_url=read_url,
                            domain=primary.domain,
                        )
                        for guild in self.bot.guilds:
                            await self.bot.publisher.sync_novel_to_guild(guild.id, refreshed)

            await self.bot.db.conn.commit()
            await self.bot.db.update_job(
                job_id,
                status=JobStatus.COMPLETED.value,
                items_processed=checked,
                items_total=checked,
            )
            logger.info("Tracked chapter watch finished: checked=%d releases=%d", checked, releases_found)
        except Exception as exc:
            logger.exception("Hourly tracked chapter watch loop error: %s", exc)
            await self.bot.db.update_job(job_id, status=JobStatus.FAILED.value, error_log=str(exc))

    @hourly_chapter_watch_loop.before_loop
    async def before_hourly_watch(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: CelestialArchiveBot) -> None:
    await bot.add_cog(ChapterWatcherCog(bot))