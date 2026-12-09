from __future__ import annotations

import logging
import sys
from contextvars import ContextVar
from typing import Optional

_correlation_id: ContextVar[str] = ContextVar("correlation_id", default="-")
_guild_ctx: ContextVar[str] = ContextVar("guild_ctx", default="-")
_job_ctx: ContextVar[str] = ContextVar("job_ctx", default="-")


def set_log_context(
    *,
    correlation_id: Optional[str] = None,
    guild_id: Optional[str | int] = None,
    job_id: Optional[str | int] = None,
) -> None:
    """Bind structured context tokens to the current async execution context."""
    if correlation_id is not None:
        _correlation_id.set(str(correlation_id))
    if guild_id is not None:
        _guild_ctx.set(str(guild_id))
    if job_id is not None:
        _job_ctx.set(str(job_id))


def clear_log_context() -> None:
    _correlation_id.set("-")
    _guild_ctx.set("-")
    _job_ctx.set("-")


class ContextualFormatter(logging.Formatter):
    """Injects correlation, guild, and job context fields into every log record."""

    def format(self, record: logging.LogRecord) -> str:
        record.cid = _correlation_id.get()
        record.gid = _guild_ctx.get()
        record.jid = _job_ctx.get()
        return super().format(record)


def configure_logging(level: str = "INFO", style: str = "casual") -> None:
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    handler = logging.StreamHandler(sys.stdout)

    if style.lower() == "clean":
        fmt = "%(asctime)s | %(levelname)-8s | %(name)-20s | cid=%(cid)s gid=%(gid)s job=%(jid)s | %(message)s"
    else:
        fmt = "%(asctime)s | %(levelname)-8s | %(name)-20s | cid=%(cid)s gid=%(gid)s job=%(jid)s | ✨ %(message)s"

    handler.setFormatter(
        ContextualFormatter(
            fmt=fmt,
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )

    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(numeric_level)
    root.addHandler(handler)

    # Keep noisy third-party loggers tidy unless something important happens
    logging.getLogger("discord.http").setLevel(logging.WARNING)
    logging.getLogger("discord.gateway").setLevel(logging.INFO)
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)