from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional

import discord

from core.models import (
    BRAND_COLORS,
    ContentRating,
    NovelRecord,
    RATING_BADGES,
    ReadingStatus,
    STATUS_BADGES,
)
from core.presentation.formatting import (
    discord_relative_ts,
    format_chapter_progress,
    format_tag_pills,
    truncate_text,
)


def build_novel_embed(novel: NovelRecord) -> discord.Embed:
    """Unified Celestial Archive novel card used across library commands, sync, and previews."""
    if novel.content_rating == ContentRating.EXPLICIT.value:
        color = BRAND_COLORS["crimson"]
    elif novel.is_favorite:
        color = BRAND_COLORS["gold"]
    elif novel.reading_status == ReadingStatus.COMPLETED.value:
        color = BRAND_COLORS["emerald"]
    else:
        color = BRAND_COLORS["violet"]

    badges_prefix: List[str] = []
    if novel.is_favorite:
        badges_prefix.append("⭐")
    if novel.track_updates:
        badges_prefix.append("🔔")
    if novel.needs_review:
        badges_prefix.append("🧐")

    prefix_str = f"{''.join(badges_prefix)} " if badges_prefix else ""
    synopsis_text = truncate_text(
        novel.synopsis,
        limit=460,
        fallback="*No synopsis recorded yet. Edit via Web Dashboard or re-scrape metadata.*",
    )

    embed = discord.Embed(
        title=f"{prefix_str}{novel.title}"[:256],
        description=synopsis_text,
        color=color,
    )

    primary_mirror = next(
        (m for m in novel.mirrors if m.is_primary),
        novel.mirrors[0] if novel.mirrors else None,
    )
    if primary_mirror:
        embed.url = primary_mirror.canonical_url

    if novel.cover_url:
        embed.set_thumbnail(url=novel.cover_url)

    status_label = STATUS_BADGES.get(novel.reading_status, novel.reading_status)
    rating_label = RATING_BADGES.get(novel.content_rating, novel.content_rating)
    chapter_text = format_chapter_progress(novel.latest_chapter, novel.total_chapters)

    embed.add_field(name="📚 Shelf Status", value=status_label, inline=True)
    embed.add_field(name="🛡️ Content Rating", value=rating_label, inline=True)
    embed.add_field(name="📖 Latest Release", value=chapter_text, inline=True)

    if novel.author:
        embed.add_field(name="✍️ Author", value=truncate_text(novel.author, 100), inline=True)
    if novel.origin_language and novel.origin_language != "UNKNOWN":
        embed.add_field(name="🌐 Origin", value=f"`{novel.origin_language}`", inline=True)
    if novel.avg_rating is not None:
        embed.add_field(
            name="⭐ Community Score",
            value=f"**{novel.avg_rating}/10** ({novel.review_count} review{'s' if novel.review_count != 1 else ''})",
            inline=True,
        )

    if novel.genres:
        embed.add_field(name="🎭 Genres", value=format_tag_pills(novel.genres, limit=8), inline=False)
    if novel.themes:
        embed.add_field(name="🏷️ Themes & Tropes", value=format_tag_pills(novel.themes, limit=8), inline=False)

    if novel.mirrors:
        mirror_lines: List[str] = []
        for m in novel.mirrors[:5]:
            health_icon = "🟢" if m.http_status < 400 else f"🔴 (`HTTP {m.http_status}`)"
            primary_tag = " • **Primary**" if m.is_primary else ""
            ch_tag = f" *(Ch. {m.domain_chapter_count})*" if m.domain_chapter_count > 0 else ""
            mirror_lines.append(f"{health_icon} [{m.domain}]({m.canonical_url}){primary_tag}{ch_tag}")
        if len(novel.mirrors) > 5:
            mirror_lines.append(f"*...and {len(novel.mirrors) - 5} additional mirror(s)*")
        embed.add_field(
            name=f"🔗 Verified Mirrors ({len(novel.mirrors)})",
            value="\n".join(mirror_lines)[:1024],
            inline=False,
        )

    alert_state = " • 🔔 Hourly Alerts ON" if novel.track_updates else ""
    embed.set_footer(text=f"Celestial Archive Pro • ID #{novel.id} • {novel.canonical_slug}{alert_state}")
    return embed


def build_chapter_alert_embed(
    novel: NovelRecord,
    old_chapter: int,
    new_chapter: int,
    chapter_url: str,
    domain: str,
) -> discord.Embed:
    """Rich #updates release card for tracked series."""
    status_label = STATUS_BADGES.get(novel.reading_status, novel.reading_status)
    rating_label = RATING_BADGES.get(novel.content_rating, novel.content_rating)
    delta = max(1, new_chapter - old_chapter)
    synopsis_preview = truncate_text(
        novel.synopsis,
        limit=280,
        fallback="*Tracked series update detected by Celestial Archive.*",
    )

    embed = discord.Embed(
        title=f"✨ Chapter {new_chapter} Released — {novel.title}"[:256],
        url=chapter_url,
        description=synopsis_preview,
        color=BRAND_COLORS["gold"],
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    embed.set_author(name="Celestial Archive Pro • Live Chapter Tracker")
    if novel.cover_url:
        embed.set_thumbnail(url=novel.cover_url)

    embed.add_field(
        name="📈 Chapter Jump",
        value=f"Ch. {old_chapter:,} ➔ **Ch. {new_chapter:,}** (`+{delta}`)",
        inline=True,
    )
    embed.add_field(name="🌐 Source Mirror", value=f"`{domain}`", inline=True)
    embed.add_field(name="📚 Shelf & Rating", value=f"{status_label} • {rating_label}", inline=True)

    if novel.genres or novel.themes:
        embed.add_field(
            name="🏷️ Tags",
            value=format_tag_pills(novel.genres + novel.themes, limit=6),
            inline=False,
        )

    embed.add_field(
        name="🔗 Read Now",
        value=f"[Open Chapter {new_chapter} on {domain}]({chapter_url}) • Detected {discord_relative_ts()}",
        inline=False,
    )
    embed.set_footer(text=f"Novel ID #{novel.id} • Once-per-chapter alert deduplication active")
    return embed


def build_triage_comparison_embed(
    new_novel: NovelRecord,
    candidate_id: int,
    candidate_title: str,
    score: float,
    reason: str,
    existing_novel: Optional[NovelRecord] = None,
) -> discord.Embed:
    """Side-by-side duplicate triage card for #needs-review."""
    embed = discord.Embed(
        title="🧐 Duplicate Triage Required",
        description=(
            f"Incoming entry **#{new_novel.id} {new_novel.title}** triggered a similarity match "
            f"against existing archive record **#{candidate_id} {candidate_title}**."
        ),
        color=BRAND_COLORS["amber"],
        timestamp=datetime.datetime.now(datetime.timezone.utc),
    )
    embed.add_field(name="🎯 Match Confidence", value=f"**{score:.1f}%**", inline=True)
    embed.add_field(name="🔍 Match Signal", value=reason[:120], inline=True)

    new_url = new_novel.mirrors[0].canonical_url if new_novel.mirrors else "N/A"
    new_domain = new_novel.mirrors[0].domain if new_novel.mirrors else "unknown"
    embed.add_field(
        name=f"🆕 Incoming (#{new_novel.id})",
        value=(
            f"**Title:** {new_novel.title}\n"
            f"**Author:** {new_novel.author or '*Unknown*'}\n"
            f"**Chapter:** Ch. {new_novel.latest_chapter}\n"
            f"**URL:** [{new_domain}]({new_url})"
        )[:1024],
        inline=False,
    )

    if existing_novel:
        ex_url = existing_novel.mirrors[0].canonical_url if existing_novel.mirrors else "N/A"
        ex_domain = existing_novel.mirrors[0].domain if existing_novel.mirrors else "unknown"
        embed.add_field(
            name=f"📚 Existing Canonical (#{existing_novel.id})",
            value=(
                f"**Title:** {existing_novel.title}\n"
                f"**Author:** {existing_novel.author or '*Unknown*'}\n"
                f"**Status:** {existing_novel.reading_status} • Ch. {existing_novel.latest_chapter} ({len(existing_novel.mirrors)} mirror(s))\n"
                f"**Primary:** [{ex_domain}]({ex_url})"
            )[:1024],
            inline=False,
        )

    embed.set_footer(text="Merge consolidates mirrors & aliases • Keep Separate whitelists this pair")
    return embed


def build_error_embed(title: str, detail: str, hint: Optional[str] = None) -> discord.Embed:
    desc = detail
    if hint:
        desc += f"\n\n💡 **Next Step:** {hint}"
    return discord.Embed(title=f"⚠️ {title}", description=desc[:4000], color=BRAND_COLORS["crimson"])


def build_success_embed(title: str, detail: str, fields: Optional[Dict[str, str]] = None) -> discord.Embed:
    embed = discord.Embed(title=f"✅ {title}", description=detail[:4000], color=BRAND_COLORS["emerald"])
    if fields:
        for k, v in fields.items():
            embed.add_field(name=k, value=v[:1024], inline=True)
    return embed