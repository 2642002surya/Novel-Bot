from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Optional, Set


@dataclass(frozen=True)
class AppSettings:
    """Validated runtime settings loaded from environment variables with safe defaults."""

    # Discord
    discord_token: str
    command_prefix: str = "!"
    default_guild_id: int = 0
    update_alert_user_id: Optional[str] = None

    # Database & Backup
    database_path: str = "data/celestial_archive.db"
    backup_dir: str = "backups"
    backup_retention_days: int = 7

    # Web Dashboard & Auth
    dashboard_host: str = "127.0.0.1"
    dashboard_port: int = 8080
    dashboard_public_url: Optional[str] = None
    dashboard_admin_user: str = "admin"
    dashboard_password_hash: str = ""
    session_secret_key: str = ""
    cookie_secure: bool = False

    # Scanner & Metadata Scraper
    max_concurrent_scrapes: int = 3
    domain_scrape_delay_sec: float = 1.5
    max_dedicated_channels: int = 25
    max_guild_channels_safe: int = 450
    target_novel_domains: Set[str] = field(default_factory=set)
    ignored_url_keywords: Set[str] = field(default_factory=set)

    # Observability
    log_level: str = "INFO"
    app_version: str = "3.0.0"

    @classmethod
    def from_env(cls) -> "AppSettings":
        def _int(key: str, default: int) -> int:
            raw = os.getenv(key, "").strip()
            if not raw:
                return default
            try:
                return int(raw)
            except ValueError:
                return default

        def _float(key: str, default: float) -> float:
            raw = os.getenv(key, "").strip()
            if not raw:
                return default
            try:
                return float(raw)
            except ValueError:
                return default

        def _csv_set(key: str) -> Set[str]:
            raw = os.getenv(key, "").strip()
            if not raw:
                return set()
            return {item.strip().lower() for item in raw.split(",") if item.strip()}

        return cls(
            discord_token=os.getenv("DISCORD_TOKEN", "").strip(),
            command_prefix=os.getenv("DISCORD_COMMAND_PREFIX", "!").strip() or "!",
            default_guild_id=_int("DEFAULT_GUILD_ID", 0),
            update_alert_user_id=os.getenv("UPDATE_ALERT_USER_ID", "").strip() or None,
            database_path=os.getenv("DATABASE_PATH", "data/celestial_archive.db").strip(),
            backup_dir=os.getenv("BACKUP_DIR", "backups").strip(),
            backup_retention_days=max(1, _int("BACKUP_RETENTION_DAYS", 7)),
            dashboard_host=os.getenv("DASHBOARD_HOST", "127.0.0.1").strip() or "127.0.0.1",
            dashboard_port=_int("DASHBOARD_PORT", 8080),
            dashboard_public_url=os.getenv("DASHBOARD_PUBLIC_URL", "").strip() or None,
            dashboard_admin_user=os.getenv("DASHBOARD_ADMIN_USER", "admin").strip() or "admin",
            dashboard_password_hash=os.getenv("DASHBOARD_PASSWORD_HASH", "").strip(),
            session_secret_key=os.getenv("SESSION_SECRET_KEY", "").strip(),
            cookie_secure=os.getenv("COOKIE_SECURE", "false").strip().lower() == "true",
            max_concurrent_scrapes=max(1, _int("MAX_CONCURRENT_SCRAPES", 3)),
            domain_scrape_delay_sec=max(0.2, _float("DOMAIN_SCRAPE_DELAY_SEC", 1.5)),
            max_dedicated_channels=max(1, min(50, _int("MAX_DEDICATED_CHANNELS", 25))),
            max_guild_channels_safe=max(50, min(500, _int("MAX_GUILD_CHANNELS_SAFE", 450))),
            target_novel_domains=_csv_set("TARGET_NOVEL_DOMAINS"),
            ignored_url_keywords=_csv_set("IGNORED_URL_KEYWORDS"),
            log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO",
            app_version=os.getenv("APP_VERSION", "3.0.0").strip() or "3.0.0",
        )

    def validate_startup(self) -> list[str]:
        """Return a list of fatal startup errors if required secrets are missing."""
        errors: list[str] = []
        if not self.discord_token or self.discord_token == "your_discord_bot_token_here":
            errors.append("DISCORD_TOKEN is missing or still set to the placeholder value.")
        if not (1 <= self.dashboard_port <= 65535):
            errors.append(f"DASHBOARD_PORT ({self.dashboard_port}) must be between 1 and 65535.")
        return errors

    @property
    def resolved_dashboard_url(self) -> str:
        if self.dashboard_public_url:
            return self.dashboard_public_url
        host = "localhost" if self.dashboard_host in ("0.0.0.0", "127.0.0.1") else self.dashboard_host
        return f"http://{host}:{self.dashboard_port}"