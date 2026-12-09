from __future__ import annotations

from typing import TYPE_CHECKING, Dict, List, Optional

import discord
from discord import app_commands
from discord.ext import commands

from core.models import (
    BRAND_COLORS,
    CONTENT_RATING_LIST,
    GENRE_LIST,
    NovelRecord,
    READING_STATUS_LIST,
    ReadingStatus,
    THEME_LIST,
)
from core.presentation.embeds import build_error_embed, build_novel_embed, build_success_embed
from core.presentation.formatting import format_chapter_progress
from core.utils import slugify

if TYPE_CHECKING:
    from bot import CelestialArchiveBot


class NovelActionView(discord.ui.View):
    """Stateful interactive reader & curator controls attached to novel embeds."""

    def __init__(self, bot: CelestialArchiveBot, novel: NovelRecord) -> None:
        super().__init__(timeout=300)
        self.bot = bot
        self.novel = novel
        self._sync_button_states()

    def _sync_button_states(self) -> None:
        self.clear_items()

        primary = next(
            (m for m in self.novel.mirrors if m.is_primary),
            self.novel.mirrors[0] if self.novel.mirrors else None,
        )
        if primary:
            self.add_item(
                discord.ui.Button(
                    label=f"Read on {primary.domain}",
                    style=discord.ButtonStyle.link,
                    url=primary.canonical_url,
                    emoji="🔗",
                )
            )

        track_btn = discord.ui.Button(
            label="Track Reading",
            style=discord.ButtonStyle.primary,
            emoji="📖",
        )
        track_btn.callback = self.track_btn_callback  # type: ignore[method-assign]
        self.add_item(track_btn)

        notify_btn = discord.ui.Button(
            label="Alerts: ON" if self.novel.track_updates else "Notify Updates",
            style=discord.ButtonStyle.success if self.novel.track_updates else discord.ButtonStyle.secondary,
            emoji="🔔" if self.novel.track_updates else "🔕",
        )
        notify_btn.callback = self.notify_updates_btn_callback  # type: ignore[method-assign]
        self.add_item(notify_btn)

        fav_btn = discord.ui.Button(
            label="Favorited" if self.novel.is_favorite else "Favorite",
            style=discord.ButtonStyle.success if self.novel.is_favorite else discord.ButtonStyle.secondary,
            emoji="⭐",
        )
        fav_btn.callback = self.fav_btn_callback  # type: ignore[method-assign]
        self.add_item(fav_btn)

    async def track_btn_callback(self, interaction: discord.Interaction) -> None:
        if self.novel.id is None:
            return
        await self.bot.db.upsert_user_progress(
            user_id=str(interaction.user.id),
            novel_id=self.novel.id,
            reading_status=ReadingStatus.READING.value,
        )
        await interaction.response.send_message(
            f"📖 Added **{self.novel.title}** (`#{self.novel.id}`) to your personal reading list!",
            ephemeral=True,
        )

    async def notify_updates_btn_callback(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not interaction.user.guild_permissions.manage_messages:
            await interaction.response.send_message(
                "Only library curators (`Manage Messages`) can toggle `#updates` chapter alerts.",
                ephemeral=True,
            )
            return
        if self.novel.id is None:
            return
        new_track = not self.novel.track_updates
        updated = await self.bot.db.update_novel(
            self.novel.id,
            {
                "track_updates": new_track,
                "notify_user_id": str(interaction.user.id) if new_track else None,
                "last_notified_chapter": self.novel.latest_chapter,
            },
        )
        if updated:
            self.novel = updated
            self._sync_button_states()
            await interaction.response.edit_message(embed=build_novel_embed(updated), view=self)
            state_msg = (
                f"🔔 Enabled hourly `#updates` chapter alerts for **{updated.title}** (will ping {interaction.user.mention} once per new chapter)."
                if new_track
                else f"🔕 Disabled `#updates` chapter alerts for **{updated.title}**."
            )
            await interaction.followup.send(state_msg, ephemeral=True)

    async def fav_btn_callback(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not interaction.user.guild_permissions.manage_messages:
            await interaction.response.send_message(
                "Only library curators (`Manage Messages`) can toggle server-wide Favorite status.",
                ephemeral=True,
            )
            return
        if self.novel.id is None:
            return
        new_fav = not self.novel.is_favorite
        updated = await self.bot.db.update_novel(self.novel.id, {"is_favorite": new_fav})
        if updated:
            self.novel = updated
            self._sync_button_states()
            await self.bot.publisher.sync_novel_to_guild(interaction.guild.id, updated)
            await interaction.response.edit_message(embed=build_novel_embed(updated), view=self)


class NovelLibraryCog(commands.Cog):
    """
    Core library slash command groups:
      /novel   -> search, info, random, add, track, statistics, ignore, unignore
      /reading -> start, progress, completed, list
      /library -> classify, merge, sync
    """

    def __init__(self, bot: CelestialArchiveBot) -> None:
        self.bot = bot

    # =========================================================================
    # /novel Command Group
    # =========================================================================

    novel_group = app_commands.Group(
        name="novel",
        description="Search, inspect, discover, and add novels to Celestial Archive Pro",
    )

    @novel_group.command(name="search", description="Search novels by title, alternate alias, or author")
    @app_commands.describe(
        query="Search keywords",
        status="Optional reading status filter",
    )
    @app_commands.choices(
        status=[app_commands.Choice(name=s, value=s) for s in READING_STATUS_LIST]
    )
    async def novel_search(
        self,
        interaction: discord.Interaction,
        query: str,
        status: Optional[app_commands.Choice[str]] = None,
    ) -> None:
        await interaction.response.defer(ephemeral=False)
        results, total = await self.bot.db.list_novels(
            query=query,
            reading_status=status.value if status else None,
            limit=10,
        )
        if not results:
            await interaction.followup.send(
                embed=build_error_embed(
                    "No Matching Novels",
                    f"No novels found matching `{query}`" + (f" with status `{status.value}`." if status else "."),
                    hint="Try shorter keywords, check spelling, or use `/smart-search`.",
                )
            )
            return

        lines: List[str] = []
        for n in results:
            fav = "⭐ " if n.is_favorite else ""
            bell = " 🔔" if n.track_updates else ""
            author_note = f" • *{n.author}*" if n.author else ""
            lines.append(
                f"`#{n.id}` {fav}**{n.title}**{bell}{author_note} — `{n.reading_status}` • `{n.content_rating}` • Ch. {n.latest_chapter}"
            )

        embed = discord.Embed(
            title=f"🔎 Search Results for '{query}' ({total} match{'es' if total != 1 else ''})",
            description="\n".join(lines),
            color=BRAND_COLORS["gold"],
        )
        embed.set_footer(text="Use /novel info <id> to inspect covers, synopsis, and verified mirror links.")
        await interaction.followup.send(embed=embed)

    @novel_group.command(name="info", description="Display complete profile, tags, and verified mirror links for a novel")
    @app_commands.describe(novel_id="Canonical Novel ID")
    async def novel_info(self, interaction: discord.Interaction, novel_id: int) -> None:
        novel = await self.bot.db.get_novel_by_id(novel_id)
        if not novel:
            await interaction.response.send_message(
                embed=build_error_embed("Novel Not Found", f"Canonical Novel ID `#{novel_id}` does not exist."),
                ephemeral=True,
            )
            return
        embed = build_novel_embed(novel)
        view = NovelActionView(self.bot, novel)
        await interaction.response.send_message(embed=embed, view=view)

    @novel_group.command(name="random", description="Discover a random verified novel from the archive")
    @app_commands.describe(
        genre="Optional genre filter",
        status="Optional reading status filter",
    )
    @app_commands.choices(
        genre=[app_commands.Choice(name=g, value=g) for g in GENRE_LIST],
        status=[app_commands.Choice(name=s, value=s) for s in READING_STATUS_LIST],
    )
    async def novel_random(
        self,
        interaction: discord.Interaction,
        genre: Optional[app_commands.Choice[str]] = None,
        status: Optional[app_commands.Choice[str]] = None,
    ) -> None:
        novel = await self.bot.db.get_random_novel(
            genre=genre.value if genre else None,
            reading_status=status.value if status else None,
            exclude_explicit=True,
        )
        if not novel:
            await interaction.response.send_message(
                embed=build_error_embed(
                    "No Matching Discovery",
                    "No SFW novels matched those genre/status filters.",
                    hint="Try running `/novel random` without filters.",
                ),
                ephemeral=True,
            )
            return
        embed = build_novel_embed(novel)
        embed.set_author(name="🎲 Celestial Archive • Random Discovery")
        view = NovelActionView(self.bot, novel)
        await interaction.response.send_message(embed=embed, view=view)

    @novel_group.command(name="add", description="Ingest a novel URL and optionally set its canonical title")
    @app_commands.describe(url="Series or chapter URL", title="Optional override title")
    async def novel_add(
        self,
        interaction: discord.Interaction,
        url: str,
        title: Optional[str] = None,
    ) -> None:
        await interaction.response.defer(ephemeral=True)
        scanner_cog = self.bot.get_cog("NovelScannerCog")
        if scanner_cog is None:
            await interaction.followup.send("Scanner subsystem is unavailable.", ephemeral=True)
            return
        novel = await scanner_cog.process_single_url(  # type: ignore[attr-defined]
            raw_url=url,
            guild_id=interaction.guild.id if interaction.guild else None,
            user_id=str(interaction.user.id),
            channel_name=getattr(interaction.channel, "name", None),
        )
        if not novel:
            await interaction.followup.send(
                embed=build_error_embed(
                    "URL Rejected",
                    "The link was invalid, private/unsafe, blacklisted, or from a filtered domain.",
                    hint="Verify the link starts with `https://` and points to a novel series or chapter page.",
                ),
                ephemeral=True,
            )
            return
        if title and title.strip() and novel.id is not None:
            novel = await self.bot.db.update_novel(
                novel.id, {"title": title.strip(), "metadata_locked": True}
            ) or novel
            if interaction.guild:
                await self.bot.publisher.sync_novel_to_guild(interaction.guild.id, novel)

        await interaction.followup.send(
            content=f"✅ Archived as **#{novel.id} {novel.title}**.",
            embed=build_novel_embed(novel),
            ephemeral=True,
        )

    @novel_group.command(name="track", description="Enable or disable hourly #updates chapter release pings for a novel")
    @app_commands.checks.has_permissions(manage_messages=True)
    @app_commands.describe(
        novel_id="Canonical Novel ID",
        enabled="True to watch hourly for new chapters, False to stop",
    )
    async def novel_track(
        self,
        interaction: discord.Interaction,
        novel_id: int,
        enabled: bool = True,
    ) -> None:
        novel = await self.bot.db.get_novel_by_id(novel_id)
        if not novel:
            await interaction.response.send_message(
                embed=build_error_embed("Novel Not Found", f"Novel `#{novel_id}` was not found."),
                ephemeral=True,
            )
            return
        await self.bot.db.update_novel(
            novel_id,
            {
                "track_updates": enabled,
                "notify_user_id": str(interaction.user.id) if enabled else None,
                "last_notified_chapter": novel.latest_chapter,
            },
        )
        await self.bot.db.log_audit(
            actor_type="discord_curator",
            actor_id=str(interaction.user.id),
            action="TOGGLE_TRACK_UPDATES",
            entity_type="novel",
            entity_id=str(novel_id),
            diff={"track_updates": enabled},
            guild_id=str(interaction.guild.id) if interaction.guild else None,
        )
        if enabled:
            await interaction.response.send_message(
                f"🔔 Hourly `#updates` tracking enabled for **#{novel.id} {novel.title}** (current: Ch. {novel.latest_chapter}). You will be pinged once when Chapter {novel.latest_chapter + 1}+ drops.",
                ephemeral=True,
            )
        else:
            await interaction.response.send_message(
                f"🔕 Stopped hourly chapter tracking for **#{novel.id} {novel.title}**.",
                ephemeral=True,
            )

    @novel_group.command(name="ignore", description="Blacklist a novel title or slug so future scans skip it")
    @app_commands.checks.has_permissions(manage_messages=True)
    @app_commands.describe(novel_or_slug="Novel title or slug to ignore")
    async def novel_ignore(self, interaction: discord.Interaction, novel_or_slug: str) -> None:
        if not interaction.guild:
            await interaction.response.send_message("Run this command inside a server.", ephemeral=True)
            return
        clean_slug = slugify(novel_or_slug)
        await self.bot.db.ignore_novel_slug(str(interaction.guild.id), clean_slug)
        await self.bot.db.log_audit(
            actor_type="discord_curator",
            actor_id=str(interaction.user.id),
            action="IGNORE_NOVEL",
            entity_type="novel_slug",
            entity_id=clean_slug,
            guild_id=str(interaction.guild.id),
        )
        await interaction.response.send_message(
            f"🔕 Ignored `{clean_slug}` — future scans and duplicate alerts will skip this novel.",
            ephemeral=True,
        )

    @novel_group.command(name="unignore", description="Remove a novel title or slug from the server ignore list")
    @app_commands.checks.has_permissions(manage_messages=True)
    @app_commands.describe(novel_or_slug="Novel title or slug to re-enable")
    async def novel_unignore(self, interaction: discord.Interaction, novel_or_slug: str) -> None:
        if not interaction.guild:
            await interaction.response.send_message("Run this command inside a server.", ephemeral=True)
            return
        clean_slug = slugify(novel_or_slug)
        removed = await self.bot.db.unignore_novel_slug(str(interaction.guild.id), clean_slug)
        if removed:
            await self.bot.db.log_audit(
                actor_type="discord_curator",
                actor_id=str(interaction.user.id),
                action="UNIGNORE_NOVEL",
                entity_type="novel_slug",
                entity_id=clean_slug,
                guild_id=str(interaction.guild.id),
            )
            await interaction.response.send_message(
                f"✅ Removed `{clean_slug}` from the ignore list.", ephemeral=True
            )
        else:
            await interaction.response.send_message(
                f"ℹ️ `{clean_slug}` was not found in the ignore list.", ephemeral=True
            )

    @novel_group.command(name="statistics", description="View live collection analytics across status, rating, and domains")
    async def novel_statistics(self, interaction: discord.Interaction) -> None:
        stats = await self.bot.db.get_analytics_summary()
        total = stats["total_novels"]
        classified = stats["classified_novels"]
        pct = round((classified / total) * 100) if total > 0 else 0

        embed = discord.Embed(
            title="📊 Celestial Archive Pro — Library Telemetry",
            description=f"**Catalog Classification Rate:** **{pct}%** ({classified:,} of {total:,} novels assigned a shelf)",
            color=BRAND_COLORS["gold"],
        )
        embed.add_field(name="📚 Total Novels", value=f"**{total:,}**", inline=True)
        embed.add_field(name="✓ Classified", value=f"**{classified:,}**", inline=True)
        embed.add_field(name="⭐ Favorites", value=f"**{stats['favorites_count']:,}**", inline=True)
        embed.add_field(name="🧐 Needs Review", value=f"**{stats['needs_review_count']:,}**", inline=True)
        embed.add_field(name="⚠️ Broken Mirrors", value=f"**{stats['broken_links_count']:,}**", inline=True)

        if stats["by_status"]:
            status_lines = "\n".join(f"• **{k}**: {v:,}" for k, v in stats["by_status"].items())
            embed.add_field(name="By Reading Status", value=status_lines, inline=False)

        if stats["by_domains"]:
            dom_lines = "\n".join(
                f"• `{d['domain']}`: {d['c']:,} link(s)" for d in stats["by_domains"][:5]
            )
            embed.add_field(name="Top Source Domains", value=dom_lines, inline=False)

        await interaction.response.send_message(embed=embed)

    # =========================================================================
    # /reading Command Group (Personal Reader Tracker)
    # =========================================================================

    reading_group = app_commands.Group(
        name="reading",
        description="Track your personal reading progress, scores, and completed series",
    )

    @reading_group.command(name="start", description="Start tracking a novel in your personal reading list")
    @app_commands.describe(novel_id="Canonical Novel ID", chapter="Current chapter number")
    async def reading_start(
        self, interaction: discord.Interaction, novel_id: int, chapter: int = 1
    ) -> None:
        novel = await self.bot.db.get_novel_by_id(novel_id)
        if not novel:
            await interaction.response.send_message(f"Novel `#{novel_id}` not found.", ephemeral=True)
            return
        await self.bot.db.upsert_user_progress(
            user_id=str(interaction.user.id),
            novel_id=novel_id,
            reading_status=ReadingStatus.READING.value,
            last_read_chapter=max(0, chapter),
        )
        await interaction.response.send_message(
            f"📖 Now tracking **{novel.title}** at {format_chapter_progress(max(0, chapter), novel.latest_chapter)}.",
            ephemeral=True,
        )

    @reading_group.command(name="progress", description="Update your last-read chapter and optional rating (1-10)")
    @app_commands.describe(
        novel_id="Canonical Novel ID",
        chapter="Latest chapter read",
        rating="Optional personal score (1-10)",
    )
    async def reading_progress(
        self,
        interaction: discord.Interaction,
        novel_id: int,
        chapter: int,
        rating: Optional[app_commands.Range[int, 1, 10]] = None,
    ) -> None:
        novel = await self.bot.db.get_novel_by_id(novel_id)
        if not novel:
            await interaction.response.send_message(f"Novel `#{novel_id}` not found.", ephemeral=True)
            return
        await self.bot.db.upsert_user_progress(
            user_id=str(interaction.user.id),
            novel_id=novel_id,
            last_read_chapter=max(0, chapter),
            personal_rating=rating,
        )
        rating_note = f" • Rated **{rating}/10**" if rating is not None else ""
        await interaction.response.send_message(
            f"✅ Updated **{novel.title}** progress to {format_chapter_progress(max(0, chapter), novel.latest_chapter)}{rating_note}.",
            ephemeral=True,
        )

    @reading_group.command(name="completed", description="Mark a novel as Completed in your personal tracker")
    @app_commands.describe(novel_id="Canonical Novel ID", rating="Optional final score (1-10)")
    async def reading_completed(
        self,
        interaction: discord.Interaction,
        novel_id: int,
        rating: Optional[app_commands.Range[int, 1, 10]] = None,
    ) -> None:
        novel = await self.bot.db.get_novel_by_id(novel_id)
        if not novel:
            await interaction.response.send_message(f"Novel `#{novel_id}` not found.", ephemeral=True)
            return
        await self.bot.db.upsert_user_progress(
            user_id=str(interaction.user.id),
            novel_id=novel_id,
            reading_status=ReadingStatus.COMPLETED.value,
            last_read_chapter=novel.latest_chapter,
            personal_rating=rating,
        )
        await interaction.response.send_message(
            f"🏆 Marked **{novel.title}** as **Completed** (Ch. {novel.latest_chapter}) in your reading tracker!",
            ephemeral=True,
        )

    @reading_group.command(name="list", description="View your personal reading list and chapter progress")
    async def reading_list(self, interaction: discord.Interaction) -> None:
        items = await self.bot.db.get_user_reading_list(str(interaction.user.id))
        if not items:
            await interaction.response.send_message(
                "Your reading list is empty. Use `/reading start <novel_id>` to begin tracking.",
                ephemeral=True,
            )
            return

        grouped: Dict[str, List[str]] = {}
        for it in items[:25]:
            st = it["reading_status"]
            rating_str = f" • ★ {it['personal_rating']}/10" if it["personal_rating"] else ""
            entry = f"`#{it['novel_id']}` **{it['title']}** — {format_chapter_progress(it['last_read_chapter'], it['latest_chapter'])}{rating_str}"
            grouped.setdefault(st, []).append(entry)

        embed = discord.Embed(
            title=f"📚 {interaction.user.display_name}'s Reading Tracker ({len(items)} series)",
            color=BRAND_COLORS["violet"],
        )
        for status_name, entries in grouped.items():
            embed.add_field(
                name=f"{status_name} ({len(entries)})",
                value="\n".join(entries)[:1024],
                inline=False,
            )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    # =========================================================================
    # /library Command Group (Curator Classification, Merging & Sync)
    # =========================================================================

    library_group = app_commands.Group(
        name="library",
        description="Curate multi-dimensional novel classifications, merges, and Discord sync",
        default_permissions=discord.Permissions(manage_messages=True),
    )

    @library_group.command(name="classify", description="Update orthogonal status, content rating, genre, theme, or tracking flag")
    @app_commands.describe(
        novel_id="Canonical Novel ID",
        status="Reading Status",
        rating="Content Rating (enforces Mature/Explicit isolation)",
        genre="Primary Genre tag to add",
        theme="Primary Theme/Trope tag to add",
        favorite="Mark/unmark as Favorite",
        track_updates="Enable/disable hourly #updates chapter pings for this novel",
    )
    @app_commands.choices(
        status=[app_commands.Choice(name=s, value=s) for s in READING_STATUS_LIST],
        rating=[app_commands.Choice(name=r, value=r) for r in CONTENT_RATING_LIST],
        genre=[app_commands.Choice(name=g, value=g) for g in GENRE_LIST],
        theme=[app_commands.Choice(name=t, value=t) for t in THEME_LIST],
    )
    async def library_classify(
        self,
        interaction: discord.Interaction,
        novel_id: int,
        status: Optional[app_commands.Choice[str]] = None,
        rating: Optional[app_commands.Choice[str]] = None,
        genre: Optional[app_commands.Choice[str]] = None,
        theme: Optional[app_commands.Choice[str]] = None,
        favorite: Optional[bool] = None,
        track_updates: Optional[bool] = None,
    ) -> None:
        existing = await self.bot.db.get_novel_by_id(novel_id)
        if not existing:
            await interaction.response.send_message(f"Novel `#{novel_id}` not found.", ephemeral=True)
            return

        updates: dict = {"needs_review": False, "review_reason": None}
        if status:
            updates["reading_status"] = status.value
        if rating:
            updates["content_rating"] = rating.value
        if favorite is not None:
            updates["is_favorite"] = favorite
        if track_updates is not None:
            updates["track_updates"] = track_updates
            if track_updates:
                updates["notify_user_id"] = str(interaction.user.id)
                updates["last_notified_chapter"] = existing.latest_chapter
        if genre:
            updates["genres"] = sorted(set(existing.genres + [genre.value]))
        if theme:
            updates["themes"] = sorted(set(existing.themes + [theme.value]))

        updated = await self.bot.db.update_novel(novel_id, updates)
        await self.bot.db.log_audit(
            actor_type="discord_curator",
            actor_id=str(interaction.user.id),
            action="CLASSIFY_NOVEL",
            entity_type="novel",
            entity_id=str(novel_id),
            diff=updates,
            guild_id=str(interaction.guild.id) if interaction.guild else None,
        )

        if interaction.guild and updated:
            await self.bot.publisher.sync_novel_to_guild(interaction.guild.id, updated)

        await interaction.response.send_message(
            content=f"✅ Updated classification for **#{novel_id} {updated.title if updated else existing.title}**.",
            embed=build_novel_embed(updated) if updated else None,
            ephemeral=True,
        )

    @library_group.command(name="merge", description="Merge a duplicate source novel ID into a target canonical novel ID")
    @app_commands.describe(
        source_id="Duplicate novel ID to merge and remove",
        target_id="Canonical target novel ID to keep",
    )
    async def library_merge(
        self, interaction: discord.Interaction, source_id: int, target_id: int
    ) -> None:
        merged = await self.bot.db.merge_novels(source_id, target_id)
        if not merged:
            await interaction.response.send_message(
                embed=build_error_embed(
                    "Merge Failed",
                    "Verify both Novel IDs exist and are distinct.",
                ),
                ephemeral=True,
            )
            return
        await self.bot.db.log_audit(
            actor_type="discord_curator",
            actor_id=str(interaction.user.id),
            action="MERGE_NOVELS",
            entity_type="novel",
            entity_id=str(target_id),
            diff={"source_id": source_id, "target_id": target_id},
            guild_id=str(interaction.guild.id) if interaction.guild else None,
        )
        if interaction.guild:
            await self.bot.publisher.sync_novel_to_guild(interaction.guild.id, merged)

        await interaction.response.send_message(
            embed=build_success_embed(
                "Novels Merged",
                f"Consolidated `#{source_id}` into canonical record **#{merged.id} {merged.title}** ({len(merged.mirrors)} total mirrors).",
            ),
            ephemeral=True,
        )

    @library_group.command(name="sync", description="Synchronize one novel (or up to 50 recent novels) to Discord channels")
    @app_commands.describe(novel_id="Optional specific Novel ID to sync")
    async def library_sync(
        self, interaction: discord.Interaction, novel_id: Optional[int] = None
    ) -> None:
        if not interaction.guild:
            await interaction.response.send_message("Run this command inside a server.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)

        total_mutations = 0
        checked_count = 0
        if novel_id is not None:
            novel = await self.bot.db.get_novel_by_id(novel_id)
            if not novel:
                await interaction.followup.send(f"Novel `#{novel_id}` not found.", ephemeral=True)
                return
            checked_count = 1
            total_mutations = await self.bot.publisher.sync_novel_to_guild(interaction.guild.id, novel)
        else:
            novels, _ = await self.bot.db.list_novels(limit=50)
            checked_count = len(novels)
            for n in novels:
                total_mutations += await self.bot.publisher.sync_novel_to_guild(interaction.guild.id, n)

        await interaction.followup.send(
            embed=build_success_embed(
                "Discord Synchronization Complete",
                f"Checked **{checked_count}** novel(s) and applied **{total_mutations}** post/thread update(s).",
            ),
            ephemeral=True,
        )


async def setup(bot: CelestialArchiveBot) -> None:
    await bot.add_cog(NovelLibraryCog(bot))