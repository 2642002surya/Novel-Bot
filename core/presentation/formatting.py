from __future__ import annotations

import datetime
from typing import Iterable, List, Optional


def render_progress_bar(ratio: float, width: int = 16, filled_char: str = "▰", empty_char: str = "▱") -> str:
    clamped = max(0.0, min(1.0, ratio))
    filled = int(round(width * clamped))
    return (filled_char * filled) + (empty_char * (width - filled))


def format_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours}h {mins}m {secs}s"
    if mins > 0:
        return f"{mins}m {secs}s"
    return f"{secs}s"


def truncate_text(text: Optional[str], limit: int, fallback: str = "") -> str:
    if not text:
        return fallback
    clean = text.strip()
    if len(clean) <= limit:
        return clean
    return clean[: max(1, limit - 1)].rstrip() + "…"


def format_tag_pills(tags: Iterable[str], limit: int = 8) -> str:
    items = [t for t in tags if t][:limit]
    if not items:
        return "_None assigned_"
    return " • ".join(f"`{t}`" for t in items)


def discord_relative_ts(dt: Optional[datetime.datetime] = None) -> str:
    target = dt or datetime.datetime.now(datetime.timezone.utc)
    if target.tzinfo is None:
        target = target.replace(tzinfo=datetime.timezone.utc)
    return f"<t:{int(target.timestamp())}:R>"


def format_chapter_progress(current: int, total: Optional[int] = None) -> str:
    if total and total > 0:
        pct = min(100, round((current / total) * 100))
        return f"Ch. **{current:,}** / {total:,} (`{pct}%`)"
    return f"Ch. **{current:,}**"


def build_poll_bars(options: List[str], counts: List[int]) -> str:
    total = sum(counts)
    lines: List[str] = []
    for idx, opt in enumerate(options):
        c = counts[idx]
        pct = round((c / total) * 100) if total > 0 else 0
        bar = render_progress_bar((c / total) if total > 0 else 0.0, width=10)
        lines.append(f"**{idx + 1}. {opt}**\n`{bar}` **{pct}%** (`{c}` vote{'s' if c != 1 else ''})")
    return "\n\n".join(lines)