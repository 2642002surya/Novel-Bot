from __future__ import annotations

import datetime
import time
from dataclasses import dataclass, field
from typing import Any, Optional

import discord

from core.models import BRAND_COLORS
from core.presentation.formatting import format_duration, render_progress_bar


@dataclass
class ScanTelemetry:
    """Live telemetry state for an active or recently completed server/channel scan."""

    job_id: int
    guild_id: int
    guild_name: str
    scan_type: str  # "server_scan" | "channel_scan"
    actor_id: str
    total_channels: int = 1
    channels_done: int = 0
    current_phase: str = "Discovering channels"
    current_category: str = "Initializing..."
    current_channel_id: Optional[int] = None
    current_channel_name: str = "Starting..."
    current_novel_title: str = "Waiting for first novel link..."
    current_novel_domain: str = ""
    messages_read: int = 0
    urls_processed: int = 0
    novels_created: int = 0
    mirrors_attached: int = 0
    duplicates_skipped: int = 0
    ignored_skipped: int = 0
    unsupported_skipped: int = 0
    failed_urls: int = 0
    started_at: float = field(default_factory=time.monotonic)
    finished_at: Optional[float] = None
    status: str = "RUNNING"  # "RUNNING" | "COMPLETED" | "CANCELLED" | "FAILED"
    cancel_requested: bool = False
    error_message: Optional[str] = None

    @property
    def elapsed_sec(self) -> float:
        end = self.finished_at if self.finished_at is not None else time.monotonic()
        return max(0.1, end - self.started_at)

    @property
    def progress_ratio(self) -> float:
        if self.status == "COMPLETED":
            return 1.0
        if self.total_channels <= 0:
            return 0.0
        return max(0.0, min(0.99, self.channels_done / self.total_channels))

    @property
    def eta_text(self) -> str:
        if self.status != "RUNNING":
            return "Finished"
        if self.channels_done <= 0 or self.total_channels <= 1:
            return "Estimating..."
        rate = self.channels_done / self.elapsed_sec
        remaining = max(0, self.total_channels - self.channels_done)
        eta_sec = int(remaining / max(rate, 0.01))
        if eta_sec < 60:
            return f"~{eta_sec}s remaining"
        mins, secs = divmod(eta_sec, 60)
        return f"~{mins}m {secs}s remaining"


# Compatibility aliases
render_sleek_bar = render_progress_bar


def build_scan_progress_embed(telemetry: ScanTelemetry) -> discord.Embed:
    """Build a high-contrast, live-updating Celestial Archive scan telemetry embed."""
    if telemetry.status == "COMPLETED":
        color = BRAND_COLORS["emerald"]
        header_icon = "✅"
        status_badge = "COMPLETED"
    elif telemetry.status == "CANCELLED":
        color = BRAND_COLORS["amber"]
        header_icon = "⏹️"
        status_badge = "STOPPED BY USER"
    elif telemetry.status == "FAILED":
        color = BRAND_COLORS["crimson"]
        header_icon = "❌"
        status_badge = "FAILED"
    else:
        color = BRAND_COLORS["violet"]
        header_icon = "🌌"
        status_badge = "LIVE SCANNING"

    pct = int(telemetry.progress_ratio * 100)
    bar = render_progress_bar(telemetry.progress_ratio, width=16)
    msg_rate = telemetry.messages_read / telemetry.elapsed_sec

    title_mode = "Full Server Archive Scan" if telemetry.scan_type == "server_scan" else "Channel History Scan"
    embed = discord.Embed(
        title=f"{header_icon} {title_mode} • `{status_badge}`",
        description=(
            f"**Progress:** `{bar}` **{pct}%** ({telemetry.eta_text})\n"
            f"**Server:** **{telemetry.guild_name}** • **Job:** `#{telemetry.job_id}` • **Phase:** `{telemetry.current_phase}`"
        ),
        color=color,
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )

    ch_display = (
        f"<#{telemetry.current_channel_id}> (`#{telemetry.current_channel_name}`)"
        if telemetry.current_channel_id
        else f"`#{telemetry.current_channel_name}`"
    )
    embed.add_field(
        name="📍 Active Location",
        value=f"**Category:** `{telemetry.current_category}`\n**Channel:** {ch_display}",
        inline=False,
    )

    domain_tag = f" • `{telemetry.current_novel_domain}`" if telemetry.current_novel_domain else ""
    embed.add_field(
        name="📖 Latest Novel Processed",
        value=f"**{telemetry.current_novel_title[:95]}**{domain_tag}",
        inline=False,
    )

    embed.add_field(
        name="🗂️ Channels",
        value=f"**{telemetry.channels_done}** / {telemetry.total_channels}",
        inline=True,
    )
    embed.add_field(
        name="💬 Messages Read",
        value=f"**{telemetry.messages_read:,}** ({msg_rate:.1f}/s)",
        inline=True,
    )
    embed.add_field(
        name="⏱️ Elapsed",
        value=f"**{format_duration(telemetry.elapsed_sec)}**",
        inline=True,
    )

    embed.add_field(
        name="🆕 New Novels",
        value=f"**{telemetry.novels_created:,}**",
        inline=True,
    )
    embed.add_field(
        name="🔗 Mirrors Linked",
        value=f"**{telemetry.mirrors_attached:,}**",
        inline=True,
    )
    embed.add_field(
        name="🌐 Valid URLs",
        value=f"**{telemetry.urls_processed:,}**",
        inline=True,
    )

    skipped_summary = (
        f"Exact Duplicates: **{telemetry.duplicates_skipped}** • "
        f"Ignored: **{telemetry.ignored_skipped}** • "
        f"Filtered Domain: **{telemetry.unsupported_skipped}** • "
        f"Errors: **{telemetry.failed_urls}**"
    )
    embed.add_field(name="📋 Outcome Breakdown", value=skipped_summary, inline=False)

    if telemetry.error_message:
        embed.add_field(
            name="⚠️ Error Log",
            value=f"```{telemetry.error_message[:400]}```",
            inline=False,
        )

    embed.set_footer(
        text="Auto-updates live • Use Refresh or Stop Scan buttons below"
        if telemetry.status == "RUNNING"
        else f"Triggered by {telemetry.actor_id} • Celestial Archive Pro"
    )
    return embed


class LiveScanControlView(discord.ui.View):
    """Interactive Refresh & Stop controls attached directly to the live scan progress embed."""

    def __init__(self, scanner_cog: Any, guild_id: int, dashboard_url: Optional[str] = None) -> None:
        super().__init__(timeout=900)
        self.scanner_cog = scanner_cog
        self.guild_id = guild_id
        if dashboard_url and dashboard_url.startswith("http"):
            self.add_item(
                discord.ui.Button(
                    label="Open Dashboard",
                    style=discord.ButtonStyle.link,
                    url=dashboard_url,
                    emoji="🌐",
                )
            )

    @discord.ui.button(label="Refresh Now", style=discord.ButtonStyle.primary, emoji="🔄")
    async def refresh_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        telemetry: Optional[ScanTelemetry] = self.scanner_cog.active_telemetry.get(self.guild_id)
        if not telemetry:
            await interaction.response.send_message("No recent scan telemetry found for this server.", ephemeral=True)
            return
        if telemetry.status != "RUNNING":
            for child in self.children:
                if isinstance(child, discord.ui.Button) and child.style != discord.ButtonStyle.link:
                    child.disabled = True
        await interaction.response.edit_message(embed=build_scan_progress_embed(telemetry), view=self)

    @discord.ui.button(label="Stop Scan", style=discord.ButtonStyle.danger, emoji="⏹️")
    async def stop_btn(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if not interaction.user.guild_permissions.manage_messages:
            await interaction.response.send_message("Only moderators can stop an active scan.", ephemeral=True)
            return
        telemetry: Optional[ScanTelemetry] = self.scanner_cog.active_telemetry.get(self.guild_id)
        if not telemetry or telemetry.status != "RUNNING":
            await interaction.response.send_message("No active scan is currently running.", ephemeral=True)
            return
        telemetry.cancel_requested = True
        telemetry.current_phase = "Cancelling gracefully..."
        telemetry.status = "CANCELLED"
        telemetry.finished_at = time.monotonic()
        for child in self.children:
            if isinstance(child, discord.ui.Button) and child.style != discord.ButtonStyle.link:
                child.disabled = True
        await interaction.response.edit_message(embed=build_scan_progress_embed(telemetry), view=self)