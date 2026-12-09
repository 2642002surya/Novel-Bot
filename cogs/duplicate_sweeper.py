from __future__ import annotations

import datetime
import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, List, Optional

import discord

from core.models import BRAND_COLORS
from core.presentation.embeds import build_error_embed, build_success_embed
from core.utils import format_display_path

if TYPE_CHECKING:
    from bot import CelestialArchiveBot


@dataclass
class DuplicateMessageItem:
    url: str
    message_id: int
    channel_id: int
    channel_name: str
    category_name: Optional[str]
    is_protected: bool
    chapter_num: int
    jump_url: str
    author_id: int
    created_at: datetime.datetime


class DeleteDuplicateButton(discord.ui.Button):
    def __init__(self, item: DuplicateMessageItem, display_num: int, row: int) -> None:
        self.item = item
        self.display_num = display_num
        super().__init__(
            label=f"Delete #{display_num}" if not item.is_protected else f"🛡️ Protected #{display_num}",
            style=discord.ButtonStyle.danger if not item.is_protected else discord.ButtonStyle.secondary,
            disabled=item.is_protected,
            row=row,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not interaction.user.guild_permissions.manage_messages:
            await interaction.response.send_message("Missing `Manage Messages` permission.", ephemeral=True)
            return
        if self.item.is_protected:
            await interaction.response.send_message(
                "🛡️ This link is inside a protected category and cannot be deleted.", ephemeral=True
            )
            return
        channel = interaction.guild.get_channel(self.item.channel_id)
        if not isinstance(channel, discord.TextChannel):
            await interaction.response.send_message("Channel no longer exists.", ephemeral=True)
            return
        try:
            msg = await channel.fetch_message(self.item.message_id)
            await msg.delete()
        except discord.NotFound:
            pass
        except discord.Forbidden:
            await interaction.response.send_message("Missing bot permissions to delete message.", ephemeral=True)
            return
        try:
            if interaction.message:
                await interaction.message.delete()
        except discord.HTTPException:
            pass
        await interaction.response.send_message(
            f"✅ Deleted post #{self.display_num} from <#{self.item.channel_id}>.", ephemeral=True
        )


class PaginatedNovelClusterView(discord.ui.View):
    """Interactive paginated duplicate alert with View, Delete, Smart Sweep, and Ignore buttons."""

    PAGE_SIZE = 3

    def __init__(
        self,
        bot: CelestialArchiveBot,
        canonical_slug: str,
        novel_title: str,
        items: List[DuplicateMessageItem],
        author_id: int,
        guild_id: int,
    ) -> None:
        super().__init__(timeout=400)
        self.bot = bot
        self.canonical_slug = canonical_slug
        self.novel_title = novel_title
        self.items = items
        self.author_id = author_id
        self.guild_id = guild_id
        self.current_page = 0
        self.total_pages = max(1, math.ceil(len(items) / self.PAGE_SIZE))
        self.rebuild_ui()

    def create_embed(self) -> discord.Embed:
        start = self.current_page * self.PAGE_SIZE
        page_items = self.items[start : start + self.PAGE_SIZE]
        has_protected = any(item.is_protected for item in self.items)
        deletable_count = sum(1 for item in self.items if not item.is_protected)

        embed = discord.Embed(
            title=f"📚 Duplicate Cross-Posts Detected: {self.novel_title}"[:256],
            description=(
                f"Located **{len(self.items)}** cross-posted instances (**{deletable_count}** eligible for cleanup).\n"
                f"**Page:** `{self.current_page + 1} / {self.total_pages}` • "
                f"**Showing:** `#{start + 1}–#{start + len(page_items)}`"
            ),
            color=BRAND_COLORS["crimson"] if has_protected else BRAND_COLORS["amber"],
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )

        if has_protected:
            embed.add_field(
                name="🛡️ Protected Category Notice",
                value="One or more links are in **Completed / Favorites / Long Novels** and will be preserved.",
                inline=False,
            )

        max_ch = max((item.chapter_num for item in self.items), default=-1)
        for i, item in enumerate(page_items, start=1):
            idx = start + i
            ts = int(item.created_at.timestamp())
            display_path = format_display_path(item.url)
            badges: List[str] = []
            if item.chapter_num > 0:
                if item.chapter_num == max_ch and len(self.items) > 1:
                    badges.append(f"🟢 **Ch. {item.chapter_num} (Latest)**")
                else:
                    badges.append(f"Ch. {item.chapter_num}")
            if item.is_protected:
                badges.append("🛡️ **PROTECTED**")

            badge_str = f" • {' | '.join(badges)}" if badges else ""
            cat_str = f" `{item.category_name}` > " if item.category_name else " "
            embed.add_field(
                name=f"Instance #{idx}{badge_str}",
                value=(
                    f"🔗 **URL:** [{display_path}]({item.url})\n"
                    f"📍 **Location:**{cat_str}<#{item.channel_id}> (`#{item.channel_name}`)\n"
                    f"👤 **Posted by:** <@{item.author_id}> • <t:{ts}:R> • [Jump to Message]({item.jump_url})"
                ),
                inline=False,
            )

        embed.set_footer(
            text=f"Slug: {self.canonical_slug} • Sweep keeps highest chapter/newest • Ignore blacklists slug"
        )
        return embed

    def rebuild_ui(self) -> None:
        self.clear_items()
        start = self.current_page * self.PAGE_SIZE
        page_items = self.items[start : start + self.PAGE_SIZE]

        for i, item in enumerate(page_items, start=1):
            idx = start + i
            self.add_item(
                discord.ui.Button(label=f"Jump #{idx}", url=item.jump_url, style=discord.ButtonStyle.link, row=0)
            )

        for i, item in enumerate(page_items, start=1):
            idx = start + i
            self.add_item(DeleteDuplicateButton(item=item, display_num=idx, row=1))

        if self.total_pages > 1:
            prev_btn = discord.ui.Button(
                label="◀ Prev", style=discord.ButtonStyle.secondary, disabled=(self.current_page == 0), row=2
            )
            prev_btn.callback = self.prev_page_callback  # type: ignore[method-assign]
            self.add_item(prev_btn)

            page_indicator = discord.ui.Button(
                label=f"Page {self.current_page + 1}/{self.total_pages}",
                style=discord.ButtonStyle.secondary,
                disabled=True,
                row=2,
            )
            self.add_item(page_indicator)

            next_btn = discord.ui.Button(
                label="Next ▶",
                style=discord.ButtonStyle.secondary,
                disabled=(self.current_page >= self.total_pages - 1),
                row=2,
            )
            next_btn.callback = self.next_page_callback  # type: ignore[method-assign]
            self.add_item(next_btn)

        sweep_btn = discord.ui.Button(
            label="Sweep Duplicates (Keep Latest)", style=discord.ButtonStyle.danger, emoji="🧹", row=3
        )
        sweep_btn.callback = self.sweep_duplicates_callback  # type: ignore[method-assign]
        self.add_item(sweep_btn)

        ignore_btn = discord.ui.Button(
            label="Ignore Novel", style=discord.ButtonStyle.secondary, emoji="🔕", row=3
        )
        ignore_btn.callback = self.ignore_novel_callback  # type: ignore[method-assign]
        self.add_item(ignore_btn)

    async def prev_page_callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.author_id and not interaction.user.guild_permissions.manage_messages:
            await interaction.response.send_message("Only the runner or moderators can paginate.", ephemeral=True)
            return
        if self.current_page > 0:
            self.current_page -= 1
            self.rebuild_ui()
            await interaction.response.edit_message(embed=self.create_embed(), view=self)

    async def next_page_callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.author_id and not interaction.user.guild_permissions.manage_messages:
            await interaction.response.send_message("Only the runner or moderators can paginate.", ephemeral=True)
            return
        if self.current_page < self.total_pages - 1:
            self.current_page += 1
            self.rebuild_ui()
            await interaction.response.edit_message(embed=self.create_embed(), view=self)

    async def ignore_novel_callback(self, interaction: discord.Interaction) -> None:
        if not interaction.user.guild_permissions.manage_messages:
            await interaction.response.send_message("You need `Manage Messages` to ignore novels.", ephemeral=True)
            return
        await self.bot.db.ignore_novel_slug(str(self.guild_id), self.canonical_slug)
        await self.bot.db.log_audit(
            actor_type="discord_curator",
            actor_id=str(interaction.user.id),
            action="IGNORE_NOVEL",
            entity_type="novel_slug",
            entity_id=self.canonical_slug,
            guild_id=str(self.guild_id),
        )
        ignored_embed = discord.Embed(
            title=f"🔕 Ignored: {self.novel_title}",
            description=f"Future scans and alerts will skip `{self.canonical_slug}`.\nUndo via `/novel unignore {self.canonical_slug}`.",
            color=BRAND_COLORS["emerald"],
        )
        await interaction.response.edit_message(embed=ignored_embed, view=None)

    async def sweep_duplicates_callback(self, interaction: discord.Interaction) -> None:
        if not interaction.guild or not interaction.user.guild_permissions.manage_messages:
            await interaction.response.send_message("You need `Manage Messages` to sweep duplicates.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)

        sorted_items = sorted(
            self.items,
            key=lambda it: (it.chapter_num, it.created_at.timestamp()),
            reverse=True,
        )
        keep_item = sorted_items[0]
        to_delete = sorted_items[1:]

        deleted_count = 0
        protected_skipped = 0
        for item in to_delete:
            if item.is_protected:
                protected_skipped += 1
                continue
            ch = interaction.guild.get_channel(item.channel_id)
            if isinstance(ch, discord.TextChannel):
                try:
                    msg = await ch.fetch_message(item.message_id)
                    await msg.delete()
                    deleted_count += 1
                except Exception:
                    continue

        await self.bot.db.log_audit(
            actor_type="discord_curator",
            actor_id=str(interaction.user.id),
            action="SWEEP_DUPLICATES",
            entity_type="novel_slug",
            entity_id=self.canonical_slug,
            diff={"deleted": deleted_count, "protected_skipped": protected_skipped},
            guild_id=str(self.guild_id),
        )

        try:
            if interaction.message:
                await interaction.message.delete()
        except discord.HTTPException:
            pass

        ch_note = f" (Ch. {keep_item.chapter_num})" if keep_item.chapter_num > 0 else ""
        desc = (
            f"Kept latest link{ch_note} in <#{keep_item.channel_id}>.\n"
            f"• Deleted **{deleted_count}** older duplicate message(s)."
        )
        if protected_skipped:
            desc += f"\n• 🛡️ Preserved **{protected_skipped}** protected link(s)."

        await interaction.followup.send(
            embed=build_success_embed(f"Smart Sweep Complete: {self.novel_title}", desc),
            ephemeral=True,
        )


class TriageDecisionView(discord.ui.View):
    """Interactive staff buttons posted in #needs-review for ambiguous duplicate matches."""

    def __init__(self, bot: CelestialArchiveBot, source_novel_id: int, target_novel_id: int) -> None:
        super().__init__(timeout=None)
        self.bot = bot
        self.source_novel_id = source_novel_id
        self.target_novel_id = target_novel_id

    def _disable_buttons(self) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True

    @discord.ui.button(label="Merge into Existing", style=discord.ButtonStyle.success, emoji="🔗")
    async def merge_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not interaction.user.guild_permissions.manage_messages:
            await interaction.response.send_message("Staff permission (`Manage Messages`) required.", ephemeral=True)
            return
        merged = await self.bot.db.merge_novels(self.source_novel_id, self.target_novel_id)
        if not merged:
            self._disable_buttons()
            await interaction.response.edit_message(
                embed=build_error_embed(
                    "Record No Longer Available",
                    f"Either `#{self.source_novel_id}` or `#{self.target_novel_id}` was already resolved or deleted.",
                ),
                view=self,
            )
            return
        await self.bot.db.log_audit(
            actor_type="discord_staff",
            actor_id=str(interaction.user.id),
            action="TRIAGE_MERGE",
            entity_type="novel",
            entity_id=str(self.target_novel_id),
            diff={"merged_from": self.source_novel_id},
            guild_id=str(interaction.guild.id) if interaction.guild else None,
        )
        if interaction.guild:
            await self.bot.publisher.sync_novel_to_guild(interaction.guild.id, merged)
        self._disable_buttons()
        await interaction.response.edit_message(
            content=f"✅ Merged `#{self.source_novel_id}` into **{merged.title}** (`#{merged.id}`) by {interaction.user.mention} ({len(merged.mirrors)} total mirror(s)).",
            view=self,
        )

    @discord.ui.button(label="Keep Separate", style=discord.ButtonStyle.secondary, emoji="✨")
    async def keep_separate_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not interaction.user.guild_permissions.manage_messages:
            await interaction.response.send_message("Staff permission (`Manage Messages`) required.", ephemeral=True)
            return
        await self.bot.db.ignore_duplicate_pair(self.source_novel_id, self.target_novel_id)
        updated = await self.bot.db.update_novel(
            self.source_novel_id, {"needs_review": False, "review_reason": None}
        )
        await self.bot.db.log_audit(
            actor_type="discord_staff",
            actor_id=str(interaction.user.id),
            action="TRIAGE_KEEP_SEPARATE",
            entity_type="novel",
            entity_id=str(self.source_novel_id),
            diff={"ignored_pair_with": self.target_novel_id},
            guild_id=str(interaction.guild.id) if interaction.guild else None,
        )
        if interaction.guild and updated:
            await self.bot.publisher.sync_novel_to_guild(interaction.guild.id, updated)
        self._disable_buttons()
        await interaction.response.edit_message(
            content=f"✅ Approved `#{self.source_novel_id}` as a distinct entry by {interaction.user.mention}.",
            view=self,
        )