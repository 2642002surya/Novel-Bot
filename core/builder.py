from __future__ import annotations

import datetime
import logging
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import discord

from core.database import DatabaseManager
from core.models import BRAND_COLORS, NovelRecord, SERVER_TAXONOMY
from core.utils import safe_channel_slug

logger = logging.getLogger("celestial.builder")

DISCORD_HARD_CHANNEL_LIMIT = 500
DISCORD_CATEGORY_CHANNEL_LIMIT = 50


@dataclass
class BuildPlanItem:
    action: str  # "CREATE_CATEGORY" | "CREATE_CHANNEL" | "SKIP_EXISTS"
    item_type: str  # "category" | "text" | "forum" | "announcement"
    key: str
    name: str
    category_name: str
    nsfw: bool = False
    staff_only: bool = False
    read_only: bool = False


@dataclass
class BuildPreflightReport:
    guild_id: str
    guild_name: str
    current_total_channels: int
    safe_channel_cap: int
    channels_to_create: int
    projected_total_channels: int
    can_execute: bool
    warnings: List[str] = field(default_factory=list)
    plan_items: List[BuildPlanItem] = field(default_factory=list)

    @property
    def existing_reused_count(self) -> int:
        return sum(1 for p in self.plan_items if p.action == "SKIP_EXISTS")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "guild_id": self.guild_id,
            "guild_name": self.guild_name,
            "current_total_channels": self.current_total_channels,
            "safe_channel_cap": self.safe_channel_cap,
            "channels_to_create": self.channels_to_create,
            "existing_reused": self.existing_reused_count,
            "projected_total_channels": self.projected_total_channels,
            "can_execute": self.can_execute,
            "warnings": self.warnings,
            "plan_items": [
                {
                    "action": p.action,
                    "item_type": p.item_type,
                    "key": p.key,
                    "name": p.name,
                    "category_name": p.category_name,
                    "nsfw": p.nsfw,
                    "staff_only": p.staff_only,
                }
                for p in self.plan_items
            ],
        }


class ServerBuilder:
    """
    Capacity-aware, idempotent 10-category Discord Library Taxonomy builder
    with automatic category overflow and dedicated per-series channel provisioning.
    """

    def __init__(self, bot: discord.Client, db: DatabaseManager) -> None:
        self.bot = bot
        self.db = db
        self.safe_cap = min(
            int(os.getenv("MAX_GUILD_CHANNELS_SAFE", "450")),
            DISCORD_HARD_CHANNEL_LIMIT,
        )

    async def preview_build(self, guild: discord.Guild) -> BuildPreflightReport:
        cfg = await self.db.get_guild_config(str(guild.id))
        saved_map: Dict[str, str] = cfg.get("taxonomy_map", {})

        current_total = len(guild.channels)
        warnings: List[str] = []
        plan_items: List[BuildPlanItem] = []
        new_count = 0

        me = guild.me
        if me is None or not me.guild_permissions.manage_channels:
            warnings.append("Bot lacks 'Manage Channels' permission in this guild.")

        if "COMMUNITY" not in guild.features:
            warnings.append(
                "Guild does not have Discord Community enabled; Forum/Announcement channels will fall back to standard Text channels."
            )

        existing_categories_by_name = {c.name.lower(): c for c in guild.categories}

        for cat_spec in SERVER_TAXONOMY:
            cat_key = cat_spec["key"]
            cat_name = cat_spec["category"]

            matched_cat: Optional[discord.CategoryChannel] = None
            if cat_key in saved_map:
                ch_obj = guild.get_channel(int(saved_map[cat_key]))
                if isinstance(ch_obj, discord.CategoryChannel):
                    matched_cat = ch_obj
            if matched_cat is None:
                matched_cat = existing_categories_by_name.get(cat_name.lower())

            if matched_cat is None:
                new_count += 1
                plan_items.append(
                    BuildPlanItem(
                        action="CREATE_CATEGORY",
                        item_type="category",
                        key=cat_key,
                        name=cat_name,
                        category_name=cat_name,
                        nsfw=cat_spec["nsfw"],
                        staff_only=cat_spec["staff_only"],
                    )
                )
            else:
                plan_items.append(
                    BuildPlanItem(
                        action="SKIP_EXISTS",
                        item_type="category",
                        key=cat_key,
                        name=matched_cat.name,
                        category_name=cat_name,
                    )
                )
                if len(matched_cat.channels) + len(cat_spec["channels"]) > DISCORD_CATEGORY_CHANNEL_LIMIT:
                    warnings.append(
                        f"Category '{matched_cat.name}' may exceed Discord's 50-channel per-category cap (will auto-overflow)."
                    )

            for ch_spec in cat_spec["channels"]:
                ch_key = ch_spec["key"]
                ch_name = ch_spec["name"]

                matched_ch: Optional[discord.abc.GuildChannel] = None
                if ch_key in saved_map:
                    matched_ch = guild.get_channel(int(saved_map[ch_key]))
                if matched_ch is None and matched_cat is not None:
                    for existing_child in matched_cat.channels:
                        if existing_child.name.lower() == ch_name.lower():
                            matched_ch = existing_child
                            break

                if matched_ch is None:
                    new_count += 1
                    plan_items.append(
                        BuildPlanItem(
                            action="CREATE_CHANNEL",
                            item_type=ch_spec["type"],
                            key=ch_key,
                            name=ch_name,
                            category_name=cat_name,
                            nsfw=ch_spec.get("nsfw", False),
                            staff_only=ch_spec.get("staff_only", cat_spec["staff_only"]),
                            read_only=ch_spec.get("read_only", False),
                        )
                    )
                else:
                    plan_items.append(
                        BuildPlanItem(
                            action="SKIP_EXISTS",
                            item_type=ch_spec["type"],
                            key=ch_key,
                            name=matched_ch.name,
                            category_name=cat_name,
                        )
                    )

        projected = current_total + new_count
        if projected > self.safe_cap:
            warnings.append(
                f"Projected total ({projected}) exceeds safe channel cap ({self.safe_cap} / 500 hard limit)."
            )

        can_execute = (
            me is not None
            and me.guild_permissions.manage_channels
            and projected <= self.safe_cap
        )

        return BuildPreflightReport(
            guild_id=str(guild.id),
            guild_name=guild.name,
            current_total_channels=current_total,
            safe_channel_cap=self.safe_cap,
            channels_to_create=new_count,
            projected_total_channels=projected,
            can_execute=can_execute,
            warnings=warnings,
            plan_items=plan_items,
        )

    async def _get_or_create_category_with_capacity(
        self,
        guild: discord.Guild,
        base_name: str,
        overwrites: Optional[Dict[discord.Role | discord.Member, discord.PermissionOverwrite]] = None,
    ) -> discord.CategoryChannel:
        """Return an existing category with <48 channels or create numbered overflow (Cat 2, Cat 3...)."""
        last_cat: Optional[discord.CategoryChannel] = None
        for num in range(1, 10):
            target = base_name if num == 1 else f"{base_name} {num}"
            existing = discord.utils.find(
                lambda c: c.name.lower() == target.lower(), guild.categories
            )
            if existing is None:
                return await guild.create_category(
                    name=target,
                    overwrites=overwrites or {},
                    reason="Celestial Archive Pro Library Build",
                )
            last_cat = existing
            if len(existing.channels) < 48:
                return existing
        assert last_cat is not None
        return last_cat

    async def ensure_dedicated_series_channel(
        self, guild: discord.Guild, novel: NovelRecord
    ) -> Optional[discord.TextChannel]:
        """Provision a dedicated text channel named cleanly after the novel title (no 'series-' prefix)."""
        if novel.id is None:
            return None
        cfg = await self.db.get_guild_config(str(guild.id))
        max_ded = int(cfg.get("max_dedicated_channels", 25))
        t_map: Dict[str, str] = dict(cfg.get("taxonomy_map", {}))

        ded_key = f"series_{novel.id}"
        ch_name = safe_channel_slug(novel.title, prefix="")

        if ded_key in t_map:
            existing = guild.get_channel(int(t_map[ded_key]))
            if isinstance(existing, discord.TextChannel):
                if existing.name != ch_name and guild.me and guild.me.guild_permissions.manage_channels:
                    try:
                        await existing.edit(name=ch_name)
                    except discord.HTTPException:
                        pass
                return existing

        current_dedicated = sum(1 for k in t_map if k.startswith("series_"))
        if current_dedicated >= max_ded or len(guild.channels) >= self.safe_cap:
            return None

        me = guild.me
        if me is None or not me.guild_permissions.manage_channels:
            return None

        parent_cat = await self._get_or_create_category_with_capacity(
            guild, "⚡・dedicated-series"
        )
        for existing_child in parent_cat.text_channels:
            if existing_child.name == ch_name:
                t_map[ded_key] = str(existing_child.id)
                await self.db.update_guild_config(str(guild.id), taxonomy_map=t_map)
                await self.db.update_novel(novel.id, {"has_dedicated_channel": True})
                return existing_child

        overwrites: Dict[discord.Role | discord.Member, discord.PermissionOverwrite] = {
            guild.default_role: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=False,
                create_public_threads=False,
                send_messages_in_threads=True,
            ),
            me: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                embed_links=True,
                manage_threads=True,
            ),
        }

        ch = await guild.create_text_channel(
            name=ch_name,
            category=parent_cat,
            overwrites=overwrites,
            nsfw=(novel.content_rating in ("Mature", "Explicit")),
            reason=f"Dedicated channel for #{novel.id} {novel.title}",
        )
        t_map[ded_key] = str(ch.id)
        await self.db.update_guild_config(str(guild.id), taxonomy_map=t_map)
        await self.db.update_novel(novel.id, {"has_dedicated_channel": True})
        return ch

    async def apply_build(self, guild: discord.Guild, actor_id: str = "system") -> BuildPreflightReport:
        report = await self.preview_build(guild)
        if not report.can_execute:
            return report

        cfg = await self.db.get_guild_config(str(guild.id))
        taxonomy_map: Dict[str, str] = dict(cfg.get("taxonomy_map", {}))
        has_community = "COMMUNITY" in guild.features

        default_role = guild.default_role
        bot_member = guild.me

        existing_categories_by_name = {c.name.lower(): c for c in guild.categories}
        resolved_categories: Dict[str, discord.CategoryChannel] = {}

        # Phase 1: Ensure all 10 Categories exist
        for cat_spec in SERVER_TAXONOMY:
            cat_key = cat_spec["key"]
            cat_name = cat_spec["category"]

            cat_obj: Optional[discord.CategoryChannel] = None
            if cat_key in taxonomy_map:
                candidate = guild.get_channel(int(taxonomy_map[cat_key]))
                if isinstance(candidate, discord.CategoryChannel):
                    cat_obj = candidate
            if cat_obj is None:
                cat_obj = existing_categories_by_name.get(cat_name.lower())

            if cat_obj is None:
                overwrites: Dict[discord.Role | discord.Member, discord.PermissionOverwrite] = {}
                if cat_spec["staff_only"]:
                    overwrites[default_role] = discord.PermissionOverwrite(view_channel=False)
                    if bot_member:
                        overwrites[bot_member] = discord.PermissionOverwrite(
                            view_channel=True, send_messages=True, manage_channels=True
                        )
                cat_obj = await guild.create_category(
                    name=cat_name,
                    overwrites=overwrites,
                    reason="Celestial Archive Pro Library Build",
                )

            taxonomy_map[cat_key] = str(cat_obj.id)
            resolved_categories[cat_key] = cat_obj

        # Phase 2: Ensure all Channels inside each Category exist (with automatic 48-channel overflow)
        for cat_spec in SERVER_TAXONOMY:
            cat_key = cat_spec["key"]
            base_cat_obj = resolved_categories[cat_key]

            for ch_spec in cat_spec["channels"]:
                ch_key = ch_spec["key"]
                ch_name = ch_spec["name"]
                ch_type = ch_spec["type"]
                is_nsfw = bool(ch_spec.get("nsfw", False))
                is_staff = bool(ch_spec.get("staff_only", cat_spec["staff_only"]))
                is_read_only = bool(ch_spec.get("read_only", False))

                target_cat = base_cat_obj
                if len(target_cat.channels) >= 48:
                    target_cat = await self._get_or_create_category_with_capacity(
                        guild, cat_spec["category"]
                    )

                ch_obj: Optional[discord.abc.GuildChannel] = None
                if ch_key in taxonomy_map:
                    ch_obj = guild.get_channel(int(taxonomy_map[ch_key]))
                if ch_obj is None:
                    for existing_child in target_cat.channels:
                        if existing_child.name.lower() == ch_name.lower():
                            ch_obj = existing_child
                            break

                if ch_obj is None:
                    overwrites = {}
                    if is_staff:
                        overwrites[default_role] = discord.PermissionOverwrite(view_channel=False)
                    elif is_read_only:
                        overwrites[default_role] = discord.PermissionOverwrite(
                            view_channel=True,
                            send_messages=False,
                            create_public_threads=False,
                            send_messages_in_threads=True,
                        )
                    if bot_member:
                        overwrites[bot_member] = discord.PermissionOverwrite(
                            view_channel=True,
                            send_messages=True,
                            embed_links=True,
                            manage_threads=True,
                        )

                    if ch_type == "forum" and has_community:
                        ch_obj = await guild.create_forum(
                            name=ch_name,
                            category=target_cat,
                            overwrites=overwrites,
                            nsfw=is_nsfw,
                            reason="Celestial Archive Pro Forum Index",
                        )
                    else:
                        news_flag = ch_type == "announcement" and has_community
                        ch_obj = await guild.create_text_channel(
                            name=ch_name,
                            category=target_cat,
                            overwrites=overwrites,
                            nsfw=is_nsfw,
                            news=news_flag,
                            reason="Celestial Archive Pro Library Channel",
                        )

                taxonomy_map[ch_key] = str(ch_obj.id)

        await self.db.update_guild_config(str(guild.id), taxonomy_map=taxonomy_map)
        await self.db.log_audit(
            actor_type="discord_admin",
            actor_id=actor_id,
            action="BUILD_SERVER_TAXONOMY",
            entity_type="guild",
            entity_id=str(guild.id),
            diff={"created_channels": report.channels_to_create, "mapped_keys": len(taxonomy_map)},
            guild_id=str(guild.id),
        )

        return await self.preview_build(guild)

    def build_report_embed(self, report: BuildPreflightReport, applied: bool = False) -> discord.Embed:
        title = (
            "✅ Celestial Library Taxonomy Applied"
            if applied
            else "🔍 Celestial Library Build Preview (Dry-Run — No Changes Made)"
        )
        color = BRAND_COLORS["emerald"] if report.can_execute else BRAND_COLORS["crimson"]
        embed = discord.Embed(
            title=title,
            description=f"**Server:** **{report.guild_name}** (`{report.guild_id}`)",
            color=color,
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        embed.add_field(
            name="📊 Channel Capacity Audit",
            value=(
                f"• Current Used: **{report.current_total_channels}**\n"
                f"• Reused Existing: **{report.existing_reused_count}**\n"
                f"• {'Created' if applied else 'To Create'}: **{report.channels_to_create}**\n"
                f"• Projected Total: **{report.projected_total_channels} / {report.safe_channel_cap}** (Discord Limit: 500)"
            ),
            inline=False,
        )
        if report.warnings:
            embed.add_field(
                name="⚠️ Preflight Warnings",
                value="\n".join(f"• {w}" for w in report.warnings)[:1024],
                inline=False,
            )

        creates = [
            f"• `{p.category_name}` → **#{p.name}** (`{p.item_type}`)"
            for p in report.plan_items
            if p.action == "CREATE_CHANNEL"
        ]
        if creates:
            preview_lines = "\n".join(creates[:15])
            if len(creates) > 15:
                preview_lines += f"\n*...and {len(creates) - 15} more channels.*"
            embed.add_field(name="🏗️ Planned Channel Creations", value=preview_lines[:1024], inline=False)
        else:
            embed.add_field(
                name="✨ Taxonomy Status",
                value="All 10 taxonomy categories and channels are verified and active.",
                inline=False,
            )

        embed.set_footer(text="Celestial Archive Pro • Capacity-Safe Taxonomy Engine")
        return embed