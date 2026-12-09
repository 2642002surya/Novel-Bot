from __future__ import annotations

import asyncio
import datetime
import os
import time
from typing import TYPE_CHECKING, Optional

import discord
from discord import app_commands
from discord.ext import commands

from config.logging_config import set_log_context
from core.models import BRAND_COLORS
from core.presentation.components import ConfirmActionView
from core.presentation.embeds import build_error_embed, build_success_embed
from core.presentation.formatting import discord_relative_ts, format_duration

if TYPE_CHECKING:
    from bot import CelestialArchiveBot


class ServerResetConfirmView(ConfirmActionView):
    """Two-step confirmation prompt before wiping all channels/categories in a guild."""

    def __init__(self, bot: CelestialArchiveBot, requester_id: int) -> None:
        self.bot = bot
        super().__init__(
            requester_id=requester_id,
            confirm_label="Confirm Full Server Reset",
            cancel_label="Cancel",
            confirm_style=discord.ButtonStyle.danger,
            timeout=45.0,
            on_confirm=self._execute_reset,
            on_cancel=self._cancel_reset,
        )

    async def _execute_reset(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            return
        guild = interaction.guild
        set_log_context(correlation_id=str(interaction.id), guild_id=guild.id)

        await interaction.response.edit_message(
            content="🧹 Resetting server channels and categories... Creating fresh `#general` channel.",
            view=self,
        )

        # Create the fresh #general channel first so the server always has an active landing channel
        general_ch = await guild.create_text_channel(
            name="general",
            topic="General discussion — Celestial Archive Pro",
            reason=f"Server reset initiated by {interaction.user}",
        )

        # Delete all other channels and categories
        deleted_count = 0
        for channel in list(guild.channels):
            if channel.id == general_ch.id:
                continue
            try:
                await channel.delete(reason=f"Server reset by {interaction.user}")
                deleted_count += 1
            except discord.HTTPException:
                continue

        # Clear stale guild publication & taxonomy mappings in SQLite
        await self.bot.db.conn.execute(
            "DELETE FROM discord_publications WHERE guild_id = ?", (str(guild.id),)
        )
        await self.bot.db.conn.execute(
            "UPDATE guild_config SET taxonomy_map_json = '{}' WHERE guild_id = ?", (str(guild.id),)
        )
        await self.bot.db.conn.commit()

        await self.bot.db.log_audit(
            actor_type="discord_admin",
            actor_id=str(interaction.user.id),
            action="SERVER_FULL_RESET",
            entity_type="guild",
            entity_id=str(guild.id),
            diff={"created_channel_id": str(general_ch.id), "deleted_channels": deleted_count},
            guild_id=str(guild.id),
        )

        embed = discord.Embed(
            title="✨ Server Reset Complete",
            description=(
                f"Cleared **{deleted_count}** previous channels/categories by {interaction.user.mention}.\n"
                "Run `/build preview` or `/build apply` whenever you are ready to provision the 10-category library."
            ),
            color=BRAND_COLORS["gold"],
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        embed.set_footer(text="SQLite novel archive preserved • Celestial Archive Pro")
        await general_ch.send(embed=embed)

    async def _cancel_reset(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(
            content="✅ Server reset cancelled. No channels or categories were modified.",
            view=self,
        )


class GeneralCog(commands.Cog):
    """Command center help, ping, dashboard launcher, purge, server builder, and admin operations."""

    def __init__(self, bot: CelestialArchiveBot) -> None:
        self.bot = bot

    # -------------------------------------------------------------------------
    # /ping, /help, /dashboard & /purge
    # -------------------------------------------------------------------------

    @app_commands.command(name="ping", description="Check bot gateway latency, database health, and runtime uptime")
    async def ping_command(self, interaction: discord.Interaction) -> None:
        ws_ms = round(self.bot.latency * 1000, 1)
        t0 = time.perf_counter()
        db_ok = await self.bot.db.is_healthy()
        db_ms = round((time.perf_counter() - t0) * 1000, 2)

        version = getattr(self.bot.settings, "app_version", "3.0.0")
        uptime_str = format_duration(getattr(self.bot, "uptime_seconds", 0.0))

        embed = discord.Embed(
            title=f"🏓 Pong — Celestial Archive Pro v{version}",
            description=f"**Database Health:** {'🟢 WAL Online' if db_ok else '🔴 Degraded'} • **Uptime:** `{uptime_str}`",
            color=BRAND_COLORS["emerald"] if db_ok else BRAND_COLORS["crimson"],
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        embed.add_field(name="📡 Discord Gateway", value=f"**{ws_ms} ms**", inline=True)
        embed.add_field(name="🗄️ SQLite WAL Engine", value=f"**{db_ms} ms**", inline=True)
        embed.add_field(name="🏰 Connected Guilds", value=f"**{len(self.bot.guilds)}**", inline=True)
        embed.set_footer(text=f"Extensions active: {len(getattr(self.bot, 'loaded_extensions', []))}")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="help", description="Open the Celestial Archive Pro interactive command center")
    async def help_command(self, interaction: discord.Interaction) -> None:
        dash_url = self.bot.settings.resolved_dashboard_url
        embed = discord.Embed(
            title="✨ Celestial Archive Pro — Command Center",
            description=(
                "Unified Novel Intelligence, Multi-Domain Mirror Tracking, Community Engagement, and Library Management.\n"
                f"🌐 **Web Control Center:** [{dash_url}]({dash_url})"
            ),
            color=BRAND_COLORS["gold"],
        )
        embed.add_field(
            name="📚 Discovery & Library (`/novel` — Everyone)",
            value=(
                "`/novel search <query> [status]` — Instant FTS5 search across titles, aliases & authors\n"
                "`/smart-search <prompt>` — Natural-language filter search\n"
                "`/novel info <novel_id>` — View full metadata, ratings & verified mirror links\n"
                "`/novel random [genre] [status]` — Discover a random verified SFW novel\n"
                "`/novel add <url> [title]` — Manually ingest and enrich a novel URL\n"
                "`/novel statistics` — View live collection & classification metrics"
            ),
            inline=False,
        )
        embed.add_field(
            name="📖 Personal Tracker & Community (`/reading`, `/community` — Everyone)",
            value=(
                "`/reading start` • `/reading progress` • `/reading completed` • `/reading list`\n"
                "`/community profile [member]` — View reader badges, rank & library contributions\n"
                "`/community leaderboard` — Top readers and novel archivists\n"
                "`/community spotlight` — Post a featured Novel of the Day card\n"
                "`/community poll <question> <options>` — Launch an interactive community vote"
            ),
            inline=False,
        )
        embed.add_field(
            name="🛠️ Curation & Moderation (`Manage Messages`)",
            value=(
                "`/novel track <id> [enabled]` • `/novel ignore <slug>` • `/novel unignore <slug>`\n"
                "`/library classify` • `/library merge <source_id> <target_id>` • `/library sync [id]`\n"
                "`/scan channel` • `/scan duplicates` • `/scan urls` • `/scan status`\n"
                "`/purge <amount> [bots_only]` — Bulk-delete up to 50 recent messages"
            ),
            inline=False,
        )
        embed.add_field(
            name="⚙️ Server Builder & Administration (`Administrator`)",
            value=(
                "`/scan server [full_rescan]` — Full allow-listed archive scan with live telemetry\n"
                "`/build preview` • `/build apply` • `/build audit`\n"
                "`/admin settings` • `/admin logs` • `/admin backup` • `/admin reset-server`"
            ),
            inline=False,
        )
        embed.set_footer(text="Celestial Archive Pro • Use /dashboard for a direct Web Control Center link")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="dashboard", description="Get the link to the Celestial Archive Web Control Center")
    async def dashboard_command(self, interaction: discord.Interaction) -> None:
        url = self.bot.settings.resolved_dashboard_url
        db_ok = await self.bot.db.is_healthy()

        embed = discord.Embed(
            title="🌐 Celestial Archive Pro — Web Control Center",
            description=(
                "Manage your novel catalog, resolve duplicate triage queues, inspect analytics, "
                "and configure server automation:\n\n"
                f"**Dashboard URL:** [{url}]({url})"
            ),
            color=BRAND_COLORS["violet"],
        )
        embed.add_field(name="Gateway Status", value="🟢 Online" if self.bot.is_ready() else "🟡 Syncing", inline=True)
        embed.add_field(name="Database Status", value="🟢 Ready" if db_ok else "🔴 Error", inline=True)
        view = discord.ui.View()
        if url.startswith("http"):
            view.add_item(discord.ui.Button(label="Open Web Dashboard", style=discord.ButtonStyle.link, url=url, emoji="🌐"))
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    @app_commands.command(name="purge", description="Bulk-delete up to 50 recent messages in the current channel")
    @app_commands.checks.has_permissions(manage_messages=True)
    @app_commands.describe(
        amount="Number of messages to delete (1–50, default 50)",
        bots_only="Only delete messages sent by bots",
    )
    async def purge_command(
        self,
        interaction: discord.Interaction,
        amount: app_commands.Range[int, 1, 50] = 50,
        bots_only: bool = False,
    ) -> None:
        if not interaction.guild or not isinstance(interaction.channel, discord.TextChannel):
            await interaction.response.send_message(
                embed=build_error_embed("Server Channel Required", "This command can only be used inside a server text channel."),
                ephemeral=True,
            )
            return

        perms = interaction.channel.permissions_for(interaction.guild.me)
        if not (perms.manage_messages and perms.read_message_history):
            await interaction.response.send_message(
                embed=build_error_embed(
                    "Missing Channel Permissions",
                    "I need **Manage Messages** and **Read Message History** permissions in this channel.",
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)

        check_fn = (lambda m: m.author.bot) if bots_only else (lambda m: True)
        try:
            deleted = await interaction.channel.purge(limit=amount, check=check_fn, bulk=True)
        except discord.HTTPException as exc:
            await interaction.followup.send(
                embed=build_error_embed("Purge Failed", f"Discord API rejected message purge: `{exc}`"),
                ephemeral=True,
            )
            return

        await self.bot.db.log_audit(
            actor_type="discord_staff",
            actor_id=str(interaction.user.id),
            action="CHANNEL_PURGE",
            entity_type="channel",
            entity_id=str(interaction.channel.id),
            diff={"deleted_count": len(deleted), "requested": amount, "bots_only": bots_only},
            guild_id=str(interaction.guild.id),
        )

        scope_note = " *(bot messages only)*" if bots_only else ""
        await interaction.followup.send(
            embed=build_success_embed(
                "Channel Messages Purged",
                f"Deleted **{len(deleted)}** of {amount} requested message(s) in {interaction.channel.mention}{scope_note}.",
            ),
            ephemeral=True,
        )

    # -------------------------------------------------------------------------
    # /build Command Group (preview, apply, audit)
    # -------------------------------------------------------------------------

    build_group = app_commands.Group(
        name="build",
        description="Capacity-aware 10-category Discord Library Taxonomy builder",
        default_permissions=discord.Permissions(administrator=True),
    )

    @build_group.command(name="preview", description="Simulate channel creation and audit Discord 500-channel capacity")
    async def build_preview(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            await interaction.response.send_message("This command must be run inside a server.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        report = await self.bot.builder.preview_build(interaction.guild)
        embed = self.bot.builder.build_report_embed(report, applied=False)
        await interaction.followup.send(embed=embed, ephemeral=True)

    @build_group.command(name="apply", description="Provision missing categories/channels and post starter guides")
    async def build_apply(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            await interaction.response.send_message("This command must be run inside a server.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        report = await self.bot.builder.apply_build(interaction.guild, actor_id=str(interaction.user.id))
        await self._populate_starter_guides(interaction.guild)
        embed = self.bot.builder.build_report_embed(report, applied=True)
        await interaction.followup.send(embed=embed, ephemeral=True)
        await self.bot.publisher.post_to_log_channel(interaction.guild.id, "build_reports", embed)

    async def _populate_starter_guides(self, guild: discord.Guild) -> None:
        """Post starter welcome, usage, and rules embeds into empty onboarding channels."""
        cfg = await self.bot.db.get_guild_config(str(guild.id))
        t_map = cfg.get("taxonomy_map", {})

        guides = {
            "welcome": discord.Embed(
                title="✦ Welcome to Celestial Archive Pro",
                description=(
                    "Your unified community library for discovering, tracking, and organizing web novels.\n\n"
                    "• Browse curated shelves in **Library Navigation**, **Collections**, and **Completed Library**\n"
                    "• Track your personal progress with `/reading` and earn badges via `/community profile`\n"
                    "• Check `#how-to-use` for quick command tips"
                ),
                color=BRAND_COLORS["gold"],
            ),
            "how_to_use": discord.Embed(
                title="🧭 Quick-Start Guide",
                description=(
                    "• **Search:** `/novel search <title>` or `/smart-search <description>`\n"
                    "• **Submit Links:** Paste any supported novel URL in allowed channels or use `/novel add <url>`\n"
                    "• **Track Progress:** `/reading start <id>` → `/reading progress <id> <chapter>`\n"
                    "• **Discover:** `/novel random` or `/community spotlight`"
                ),
                color=BRAND_COLORS["violet"],
            ),
            "library_rules": discord.Embed(
                title="📜 Library Standards & Guidelines",
                description=(
                    "1. **No Duplicate Spam:** The bot automatically merges multi-domain mirrors under one canonical ID.\n"
                    "2. **Age-Gated Content:** Mature (16+) and Explicit (18+) titles belong strictly in `🔞・mature-library`.\n"
                    "3. **Metadata Accuracy:** Staff review ambiguous matches in `#needs-review`."
                ),
                color=BRAND_COLORS["emerald"],
            ),
        }

        for key, embed in guides.items():
            ch_id = t_map.get(key)
            if not ch_id:
                continue
            ch = guild.get_channel(int(ch_id))
            if isinstance(ch, discord.TextChannel):
                try:
                    existing_msgs = [m async for m in ch.history(limit=1)]
                    if not existing_msgs:
                        msg = await ch.send(embed=embed)
                        await msg.pin()
                except discord.HTTPException:
                    continue

    @build_group.command(name="audit", description="Audit guild channel quota, mapped taxonomy IDs, and broken links")
    async def build_audit(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            await interaction.response.send_message("This command must be run inside a server.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        cfg = await self.bot.db.get_guild_config(str(interaction.guild.id))
        stats = await self.bot.db.get_analytics_summary()
        t_map = cfg.get("taxonomy_map", {})

        valid_channels = sum(
            1 for ch_id in t_map.values() if interaction.guild.get_channel(int(ch_id)) is not None
        )
        stale_channels = max(0, len(t_map) - valid_channels)

        embed = discord.Embed(
            title="🛡️ Guild Library & Quota Audit",
            description=f"**Server:** **{interaction.guild.name}** • Audited {discord_relative_ts()}",
            color=BRAND_COLORS["gold"],
        )
        embed.add_field(
            name="Discord Channel Quota",
            value=f"**{len(interaction.guild.channels)} / 500** channels used",
            inline=True,
        )
        embed.add_field(
            name="Taxonomy Mapping",
            value=f"**{valid_channels} / {len(t_map)}** active" + (f" (`{stale_channels}` stale)" if stale_channels else ""),
            inline=True,
        )
        embed.add_field(
            name="Catalog Health",
            value=(
                f"• Total Novels: **{stats['total_novels']:,}**\n"
                f"• Classified: **{stats['classified_novels']:,}**\n"
                f"• Needs Review: **{stats['needs_review_count']:,}**\n"
                f"• Broken Mirrors: **{stats['broken_links_count']:,}**"
            ),
            inline=False,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    # -------------------------------------------------------------------------
    # /admin Command Group (settings, logs, backup, reset-server)
    # -------------------------------------------------------------------------

    admin_group = app_commands.Group(
        name="admin",
        description="Administrative bot configuration, audit logs, backups, and server reset",
        default_permissions=discord.Permissions(administrator=True),
    )

    @admin_group.command(name="settings", description="Configure automated link scanning and dedicated channel limits")
    @app_commands.describe(
        auto_scan="Enable or disable automatic live link ingestion in this server",
        max_dedicated_channels="Maximum dedicated series channels allowed (1-50)",
    )
    async def admin_settings(
        self,
        interaction: discord.Interaction,
        auto_scan: Optional[bool] = None,
        max_dedicated_channels: Optional[app_commands.Range[int, 1, 50]] = None,
    ) -> None:
        if not interaction.guild:
            await interaction.response.send_message("This command must be run inside a server.", ephemeral=True)
            return
        cfg = await self.bot.db.update_guild_config(
            str(interaction.guild.id),
            auto_scan_enabled=auto_scan,
            max_dedicated_channels=max_dedicated_channels,
        )
        await self.bot.db.log_audit(
            actor_type="discord_admin",
            actor_id=str(interaction.user.id),
            action="UPDATE_GUILD_CONFIG",
            entity_type="guild",
            entity_id=str(interaction.guild.id),
            diff={"auto_scan_enabled": cfg["auto_scan_enabled"], "max_dedicated_channels": cfg["max_dedicated_channels"]},
            guild_id=str(interaction.guild.id),
        )
        embed = discord.Embed(
            title="⚙️ Guild Configuration",
            description=f"Settings for **{interaction.guild.name}**",
            color=BRAND_COLORS["emerald"],
        )
        embed.add_field(
            name="Auto-Scan Ingestion",
            value="🟢 Enabled" if cfg["auto_scan_enabled"] else "🔴 Disabled",
            inline=True,
        )
        embed.add_field(
            name="Max Dedicated Channels",
            value=f"**{cfg['max_dedicated_channels']}** series channels",
            inline=True,
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @admin_group.command(name="logs", description="View the 10 most recent administrative audit events")
    async def admin_logs(self, interaction: discord.Interaction) -> None:
        logs = await self.bot.db.list_audit_logs(limit=10)
        if not logs:
            await interaction.response.send_message("No audit logs recorded yet.", ephemeral=True)
            return
        lines = [
            f"`#{entry['id']}` **{entry['action']}** (`{entry['entity_type']}:{entry['entity_id']}`) by `{entry['actor_id']}` • {entry['created_at']}"
            for entry in logs
        ]
        embed = discord.Embed(
            title="📜 Recent Administrative Audit Log",
            description="\n".join(lines)[:4000],
            color=BRAND_COLORS["violet"],
        )
        embed.set_footer(text="Full immutable history available in the Web Dashboard Audit Logs view")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @admin_group.command(name="backup", description="Trigger an immediate hot SQLite database backup snapshot")
    async def admin_backup(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(ephemeral=True)
        backup_dir = os.getenv("BACKUP_DIR", "backups")
        retention = int(os.getenv("BACKUP_RETENTION_DAYS", "7"))
        snap = await asyncio.to_thread(self.bot.db.create_backup_snapshot, backup_dir, retention)
        await self.bot.db.log_audit(
            actor_type="discord_admin",
            actor_id=str(interaction.user.id),
            action="MANUAL_DB_BACKUP",
            entity_type="database",
            entity_id=snap,
            guild_id=str(interaction.guild.id) if interaction.guild else None,
        )
        await interaction.followup.send(
            embed=build_success_embed(
                "Hot SQLite Backup Verified",
                f"Snapshot saved and passed `PRAGMA integrity_check`:\n`{snap}`",
                fields={"Retention Policy": f"{retention} snapshot(s)"},
            ),
            ephemeral=True,
        )

    @admin_group.command(
        name="reset-server",
        description="Delete ALL channels and categories in this server and create one fresh #general channel",
    )
    async def admin_reset_server(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            await interaction.response.send_message("This command must be run inside a server.", ephemeral=True)
            return
        if not interaction.guild.me.guild_permissions.manage_channels:
            await interaction.response.send_message(
                embed=build_error_embed(
                    "Missing Server Permission",
                    "I need the **Manage Channels** server permission to reset channels and categories.",
                ),
                ephemeral=True,
            )
            return

        view = ServerResetConfirmView(self.bot, requester_id=interaction.user.id)
        await interaction.response.send_message(
            f"⚠️ **DESTRUCTIVE ACTION WARNING** ⚠️\n"
            f"This will permanently delete **all {len(interaction.guild.channels)} channels and categories** in "
            f"**{interaction.guild.name}** and replace them with a single empty `#general` channel.\n\n"
            f"*(Your SQLite novel database will NOT be deleted.)*\n"
            f"Click **Confirm Full Server Reset** within 45 seconds to proceed:",
            view=view,
            ephemeral=True,
        )


async def setup(bot: CelestialArchiveBot) -> None:
    await bot.add_cog(GeneralCog(bot))