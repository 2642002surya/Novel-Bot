from __future__ import annotations

import asyncio
import datetime
import logging
import os
import signal
import sys
import time
from typing import Optional

import discord
import uvicorn
from discord.ext import commands, tasks
from dotenv import load_dotenv

from config.logging_config import configure_logging, set_log_context
from config.settings import AppSettings
from core.builder import ServerBuilder
from core.database import DatabaseManager
from core.matcher import NovelMatcher
from core.metadata import MetadataFetcher
from core.presentation.embeds import build_error_embed
from core.publisher import DiscordPublisher

load_dotenv()
settings = AppSettings.from_env()
log_style = os.getenv("LOG_STYLE", "casual").strip().lower()
configure_logging(settings.log_level, style=log_style)
logger = logging.getLogger("celestial.bot")


class CelestialArchiveBot(commands.Bot):
    """
    Unified single-process runtime hosting Discord.py 2.x and the FastAPI Control Center
    over a shared asyncio event loop and WAL-mode SQLite connection.
    """

    def __init__(self, app_settings: Optional[AppSettings] = None) -> None:
        self.settings = app_settings or settings

        intents = discord.Intents.default()
        intents.message_content = True
        intents.guilds = True
        intents.members = True

        super().__init__(
            command_prefix=self.settings.command_prefix,
            intents=intents,
            help_command=None,
        )

        self.started_at_monotonic = time.monotonic()
        self.started_at_utc = datetime.datetime.now(datetime.timezone.utc)
        self.loaded_extensions: list[str] = []

        self.db = DatabaseManager(db_path=self.settings.database_path)
        self.metadata = MetadataFetcher()
        self.matcher = NovelMatcher(self.db)
        self.publisher = DiscordPublisher(self, self.db)
        self.builder = ServerBuilder(self, self.db)

        self._web_server: Optional[uvicorn.Server] = None
        self._web_task: Optional[asyncio.Task] = None
        self._closing = False

    @property
    def uptime_seconds(self) -> float:
        return max(0.0, time.monotonic() - self.started_at_monotonic)

    async def setup_hook(self) -> None:
        logger.info("📚 Stage 1/5: Opening the ancient SQLite WAL tome...")
        await self.db.connect()

        logger.info("🧩 Stage 2/5: Waking up the Discord cogs & gremlins...")
        extensions = [
            "cogs.general",
            "cogs.novel_scanner",
            "cogs.novel_library",
            "cogs.community",
            "cogs.chapter_watcher",
        ]
        for ext in extensions:
            await self.load_extension(ext)
            self.loaded_extensions.append(ext)
            logger.info("🔌 Plugged in cog: %s", ext)

        logger.info("💾 Stage 3/5: Winding up the daily backup alarm clock...")
        self.daily_backup_loop.start()

        logger.info("🌐 Stage 4/5: Firing up the FastAPI Web Control Center...")
        from web.app import create_web_app

        web_app = create_web_app(bot=self)
        config = uvicorn.Config(
            app=web_app,
            host=self.settings.dashboard_host,
            port=self.settings.dashboard_port,
            log_level="warning",
            loop="asyncio",
        )
        self._web_server = uvicorn.Server(config)
        self._web_task = asyncio.create_task(self._web_server.serve())
        logger.info(
            "🎛️ Web Control Center live at http://%s:%d (grab your coffee!)",
            self.settings.dashboard_host,
            self.settings.dashboard_port,
        )

        logger.info("🪄 Stage 5/5: Syncing slash commands with Discord...")
        if self.settings.default_guild_id > 0:
            guild_obj = discord.Object(id=self.settings.default_guild_id)
            self.tree.copy_global_to(guild=guild_obj)
            await self.tree.sync(guild=guild_obj)
            logger.info("⚡ Fast-synced slash commands to guild %d", self.settings.default_guild_id)
        await self.tree.sync()
        logger.info("🚀 Global slash command tree synced (version=%s). Ready to hoard novels!", self.settings.app_version)

    async def on_ready(self) -> None:
        if self.user:
            logger.info(
                "👁️ %s (ID: %d) is online and watching %d server(s)!",
                self.user,
                self.user.id,
                len(self.guilds),
            )
        await self.change_presence(
            activity=discord.Activity(
                type=discord.ActivityType.watching,
                name="Celestial Archive Pro • /help",
            )
        )

    async def on_app_command_error(
        self, interaction: discord.Interaction, error: discord.app_commands.AppCommandError
    ) -> None:
        cmd_name = interaction.command.qualified_name if interaction.command else "unknown"
        set_log_context(
            correlation_id=str(interaction.id),
            guild_id=interaction.guild.id if interaction.guild else "-",
        )

        if isinstance(error, discord.app_commands.MissingPermissions):
            missing = ", ".join(error.missing_permissions)
            embed = build_error_embed(
                "Insufficient Permissions",
                f"You lack the required server permission(s): `{missing}`.",
                hint="Ask a server administrator or moderator with those permissions to run this command.",
            )
        elif isinstance(error, discord.app_commands.BotMissingPermissions):
            missing = ", ".join(error.missing_permissions)
            embed = build_error_embed(
                "Bot Missing Permissions",
                f"Celestial Archive needs `{missing}` in this channel/server to complete `/{cmd_name}`.",
                hint="Grant the missing permission to the bot role and try again.",
            )
        elif isinstance(error, discord.app_commands.CommandOnCooldown):
            embed = build_error_embed(
                "Command Cooling Down",
                f"Please wait **{error.retry_after:.1f}s** before running `/{cmd_name}` again.",
            )
        elif isinstance(error, discord.app_commands.CheckFailure):
            embed = build_error_embed(
                "Access Restricted",
                f"You do not meet the requirements to run `/{cmd_name}` here.",
            )
        else:
            logger.exception("💥 Oops! Unhandled slash command error in /%s: %s", cmd_name, error)
            embed = build_error_embed(
                "Command Execution Error",
                f"An error occurred while running `/{cmd_name}`:\n`{str(error)[:300]}`",
                hint="Check `/admin logs` or the Web Dashboard Jobs & Audit view for diagnostics.",
            )

        try:
            if interaction.response.is_done():
                await interaction.followup.send(embed=embed, ephemeral=True)
            else:
                await interaction.response.send_message(embed=embed, ephemeral=True)
        except discord.HTTPException:
            pass

    @tasks.loop(hours=24)
    async def daily_backup_loop(self) -> None:
        try:
            snap_path = await asyncio.to_thread(
                self.db.create_backup_snapshot,
                self.settings.backup_dir,
                self.settings.backup_retention_days,
            )
            logger.info("🛡️ Fresh SQLite snapshot backed up & verified: %s", snap_path)
        except Exception as exc:
            logger.error("😵 Automated SQLite backup tripped: %s", exc)

    @daily_backup_loop.before_loop
    async def before_daily_backup(self) -> None:
        await self.wait_until_ready()

    async def close(self) -> None:
        if self._closing:
            return
        self._closing = True
        logger.info("🌙 Bonk! Packing up the archive & putting background loops to sleep...")
        self.daily_backup_loop.cancel()

        scanner_cog = self.get_cog("NovelScannerCog")
        if scanner_cog is not None:
            scanner_cog.daily_server_catchup_loop.cancel()  # type: ignore[attr-defined]
            for tel in getattr(scanner_cog, "active_telemetry", {}).values():
                tel.cancel_requested = True
            if getattr(scanner_cog, "_worker_task", None):
                scanner_cog._worker_task.cancel()  # type: ignore[attr-defined]

        watcher_cog = self.get_cog("ChapterWatcherCog")
        if watcher_cog is not None:
            watcher_cog.hourly_chapter_watch_loop.cancel()  # type: ignore[attr-defined]

        if self._web_server is not None:
            self._web_server.should_exit = True
        if self._web_task is not None:
            try:
                await asyncio.wait_for(self._web_task, timeout=5.0)
            except asyncio.TimeoutError:
                logger.warning("⏳ Web server took too long to pack its bags; cancelling task.")
                self._web_task.cancel()

        await asyncio.sleep(0.15)
        await self.metadata.close()
        await self.db.close()
        await super().close()
        logger.info("💤 All tucked in. See you next run!")


async def main() -> None:
    startup_errors = settings.validate_startup()
    if startup_errors:
        for err in startup_errors:
            logger.error("🚫 Configuration error: %s", err)
        sys.exit(1)

    bot = CelestialArchiveBot(settings)

    loop = asyncio.get_running_loop()
    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                loop.add_signal_handler(sig, lambda: asyncio.create_task(bot.close()))
            except NotImplementedError:
                pass

    async with bot:
        await bot.start(settings.discord_token)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("🛑 Interrupted by user — bye for now!")