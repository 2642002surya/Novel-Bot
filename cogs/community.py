from __future__ import annotations

import datetime
import random
import re
from typing import TYPE_CHECKING, Dict, List, Optional

import discord
from discord import app_commands
from discord.ext import commands

from core.models import BRAND_COLORS, GENRE_LIST, READING_STATUS_LIST, ReadingStatus, THEME_LIST
from core.presentation.embeds import build_error_embed, build_novel_embed
from core.presentation.formatting import build_poll_bars, discord_relative_ts

if TYPE_CHECKING:
    from bot import CelestialArchiveBot


class CommunityPollView(discord.ui.View):
    """Interactive button poll for community novel voting with visual progress bars & close control."""

    def __init__(self, question: str, options: List[str], creator_id: int = 0) -> None:
        super().__init__(timeout=60 * 60 * 24)
        self.question = question
        self.options = options
        self.creator_id = creator_id
        self.votes: Dict[int, int] = {}
        self.closed = False

        for idx, opt in enumerate(options):
            btn = discord.ui.Button(
                label=f"{opt[:62]} (0)",
                style=discord.ButtonStyle.secondary,
                custom_id=f"celestial_poll_{idx}",
                row=idx // 3,
            )
            btn.callback = self._make_callback(idx)  # type: ignore[method-assign]
            self.add_item(btn)

        close_btn = discord.ui.Button(
            label="Close Poll",
            style=discord.ButtonStyle.danger,
            emoji="🔒",
            row=2,
        )
        close_btn.callback = self._close_callback  # type: ignore[method-assign]
        self.add_item(close_btn)

    def _build_embed(self) -> discord.Embed:
        counts = [0] * len(self.options)
        for chosen in self.votes.values():
            counts[chosen] += 1

        total = len(self.votes)
        status_note = "🔒 **POLL CLOSED**" if self.closed else "🗳️ **ACTIVE POLL**"
        embed = discord.Embed(
            title=f"🗳️ {self.question}",
            description=f"{status_note}\n\n{build_poll_bars(self.options, counts)}",
            color=BRAND_COLORS["emerald"] if self.closed else BRAND_COLORS["violet"],
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        embed.set_footer(
            text=f"Total votes: {total} • {'Voting ended' if self.closed else 'Click a button to vote or switch your choice'}"
        )
        return embed

    def _make_callback(self, option_idx: int):
        async def callback(interaction: discord.Interaction) -> None:
            if self.closed:
                await interaction.response.send_message("This poll has already been closed.", ephemeral=True)
                return

            self.votes[interaction.user.id] = option_idx
            counts = [0] * len(self.options)
            for chosen in self.votes.values():
                counts[chosen] += 1

            for idx, child in enumerate(self.children):
                if isinstance(child, discord.ui.Button) and idx < len(self.options):
                    child.label = f"{self.options[idx][:62]} ({counts[idx]})"

            await interaction.response.edit_message(embed=self._build_embed(), view=self)

        return callback

    async def _close_callback(self, interaction: discord.Interaction) -> None:
        is_allowed = (
            interaction.user.id == self.creator_id
            or (interaction.guild is not None and interaction.user.guild_permissions.manage_messages)
        )
        if not is_allowed:
            await interaction.response.send_message(
                "Only the poll creator or a moderator can close this poll.", ephemeral=True
            )
            return
        self.closed = True
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True
        await interaction.response.edit_message(embed=self._build_embed(), view=self)


class CommunityCog(commands.Cog):
    """Achievements, leaderboards, Novel of the Day spotlights, polls, and smart natural-language search."""

    def __init__(self, bot: CelestialArchiveBot) -> None:
        self.bot = bot

    async def cog_load(self) -> None:
        """Ensure the user_reading table exists in SQLite even on upgraded v2.0 databases."""
        await self.bot.db.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_reading (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                novel_id INTEGER NOT NULL REFERENCES novels(id) ON DELETE CASCADE,
                status TEXT NOT NULL DEFAULT 'Reading',
                last_read_chapter INTEGER NOT NULL DEFAULT 0,
                personal_rating INTEGER,
                notes TEXT,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_id, novel_id)
            )
            """
        )
        await self.bot.db.conn.commit()

    # -------------------------------------------------------------------------
    # /community Command Group (profile, leaderboard, spotlight, poll)
    # -------------------------------------------------------------------------

    community_group = app_commands.Group(
        name="community",
        description="Reader badges, leaderboards, Novel of the Day spotlights, and community polls",
    )

    @community_group.command(name="profile", description="View your reader achievements, badges, and library contributions")
    async def community_profile(
        self, interaction: discord.Interaction, member: Optional[discord.Member] = None
    ) -> None:
        target = member or interaction.user
        uid = str(target.id)

        cur = await self.bot.db.conn.execute(
            """
            SELECT
                COUNT(*) AS tracked_total,
                SUM(CASE WHEN status = 'Completed' THEN 1 ELSE 0 END) AS completed_total,
                COALESCE(SUM(last_read_chapter), 0) AS chapters_total
            FROM user_reading
            WHERE user_id = ?
            """,
            (uid,),
        )
        r_row = await cur.fetchone()
        tracked = int(r_row["tracked_total"] or 0) if r_row else 0
        completed = int(r_row["completed_total"] or 0) if r_row else 0
        chapters = int(r_row["chapters_total"] or 0) if r_row else 0

        cur2 = await self.bot.db.conn.execute(
            "SELECT COUNT(*) AS c FROM novel_mirrors WHERE discovered_by_user_id = ?",
            (uid,),
        )
        m_row = await cur2.fetchone()
        links_added = int(m_row["c"] or 0) if m_row else 0

        badges: List[str] = []
        if tracked >= 1:
            badges.append("🥉 **First Chapter** — Started tracking your first novel")
        if tracked >= 25:
            badges.append("🥈 **Archive Explorer** — Tracked 25+ novels")
        if completed >= 10:
            badges.append("🥈 **Series Finisher** — Completed 10+ novels")
        if completed >= 100:
            badges.append("🥇 **Legendary Reader** — Completed 100+ novels")
        if chapters >= 1000:
            badges.append("🥇 **Thousand-Chapter Sage** — Read 1,000+ chapters")
        if links_added >= 10:
            badges.append("💎 **Library Patron** — Contributed 10+ novel mirrors")

        # Determine reader rank title
        if completed >= 100 or chapters >= 5000:
            rank_title = "Celestial Sovereign"
        elif completed >= 10 or chapters >= 1000:
            rank_title = "Astral Chronicler"
        elif tracked >= 1:
            rank_title = "Initiate Scribe"
        else:
            rank_title = "Newcomer"

        embed = discord.Embed(
            title=f"🏅 Reader Profile — {target.display_name}",
            description=f"**Archive Rank:** `{rank_title}` • **Badges Unlocked:** `{len(badges)} / 6`",
            color=BRAND_COLORS["gold"],
            timestamp=datetime.datetime.now(datetime.timezone.utc),
        )
        embed.set_thumbnail(url=target.display_avatar.url)
        embed.add_field(name="📚 Tracked Series", value=f"**{tracked:,}**", inline=True)
        embed.add_field(name="🏆 Completed", value=f"**{completed:,}**", inline=True)
        embed.add_field(name="📖 Chapters Read", value=f"**{chapters:,}**", inline=True)
        embed.add_field(name="🔗 Links Archived", value=f"**{links_added:,}**", inline=True)
        embed.add_field(
            name="🎖️ Unlocked Achievements",
            value="\n".join(badges)
            if badges
            else "_No badges unlocked yet — run `/reading start <novel_id>` to earn your first badge!_",
            inline=False,
        )
        embed.set_footer(text="Celestial Archive Pro • Reader Telemetry")
        await interaction.response.send_message(embed=embed)

    @community_group.command(name="leaderboard", description="View top readers and top novel archivists")
    async def community_leaderboard(self, interaction: discord.Interaction) -> None:
        cur_readers = await self.bot.db.conn.execute(
            """
            SELECT user_id,
                   SUM(CASE WHEN status = 'Completed' THEN 1 ELSE 0 END) AS comp,
                   COALESCE(SUM(last_read_chapter), 0) AS chaps
            FROM user_reading
            GROUP BY user_id
            ORDER BY comp DESC, chaps DESC
            LIMIT 5
            """
        )
        top_readers = await cur_readers.fetchall()

        cur_contrib = await self.bot.db.conn.execute(
            """
            SELECT discovered_by_user_id AS user_id, COUNT(*) AS cnt
            FROM novel_mirrors
            WHERE discovered_by_user_id IS NOT NULL AND discovered_by_user_id NOT LIKE 'web:%'
            GROUP BY discovered_by_user_id
            ORDER BY cnt DESC
            LIMIT 5
            """
        )
        top_contrib = await cur_contrib.fetchall()

        medals = ["🥇", "🥈", "🥉", "4️⃣", "5️⃣"]
        reader_lines = [
            f"{medals[i]} <@{r['user_id']}> — **{r['comp']}** completed • **{r['chaps']:,}** ch."
            for i, r in enumerate(top_readers)
        ] or ["_No reading records yet — use `/reading start` to join the board._"]

        contrib_lines = [
            f"{medals[i]} <@{c['user_id']}> — **{c['cnt']:,}** novel links archived"
            for i, c in enumerate(top_contrib)
        ] or ["_No contributor records yet._"]

        embed = discord.Embed(
            title="🏆 Celestial Archive Community Leaderboards",
            description=f"Ranked by completed series & chapters logged • Updated {discord_relative_ts()}",
            color=BRAND_COLORS["gold"],
        )
        embed.add_field(name="📖 Top Readers", value="\n".join(reader_lines), inline=False)
        embed.add_field(name="🔗 Top Novel Archivists", value="\n".join(contrib_lines), inline=False)
        embed.set_footer(text="Celestial Archive Pro • Community Hall of Fame")
        await interaction.response.send_message(embed=embed)

    @community_group.command(name="spotlight", description="Post a featured Novel of the Day recommendation card")
    async def community_spotlight(self, interaction: discord.Interaction) -> None:
        novels, _ = await self.bot.db.list_novels(limit=100)
        sfw = [n for n in novels if n.content_rating in ("General", "Teen")]
        if not sfw:
            await interaction.response.send_message(
                embed=build_error_embed(
                    "No Spotlight Candidates",
                    "No SFW novels are indexed in the catalog yet.",
                    hint="Ingest a novel URL with `/novel add <url>` or run `/scan channel` first.",
                ),
                ephemeral=True,
            )
            return

        pick = random.choice(sfw)
        embed = build_novel_embed(pick)
        embed.set_author(name="🌟 Celestial Archive • Featured Novel Spotlight")
        embed.set_footer(text=f"Catalog ID #{pick.id} • Use /reading start {pick.id} to track")

        from cogs.novel_library import NovelActionView

        view = NovelActionView(self.bot, pick)
        await interaction.response.send_message(embed=embed, view=view)

    @community_group.command(name="poll", description="Create an interactive button poll for community voting")
    @app_commands.describe(
        question="Poll question (e.g., Next Reading Club Novel?)",
        options="Comma-separated choices (2 to 5 options)",
    )
    async def community_poll(
        self, interaction: discord.Interaction, question: str, options: str
    ) -> None:
        parsed_opts = [o.strip() for o in options.split(",") if o.strip()][:5]
        if len(parsed_opts) < 2:
            await interaction.response.send_message(
                embed=build_error_embed(
                    "Insufficient Poll Options",
                    "Please provide between **2 and 5** comma-separated choices.",
                    hint="Example: `Lord of the Mysteries, Shadow Slave, Reverend Insanity`",
                ),
                ephemeral=True,
            )
            return

        view = CommunityPollView(
            question=question[:200],
            options=parsed_opts,
            creator_id=interaction.user.id,
        )
        await interaction.response.send_message(embed=view._build_embed(), view=view)

    # -------------------------------------------------------------------------
    # /smart-search (Natural-Language Query Parser)
    # -------------------------------------------------------------------------

    @app_commands.command(
        name="smart-search",
        description="Search using natural language (e.g., 'completed cultivation novels with rich protagonist')",
    )
    @app_commands.describe(prompt="Describe what kind of novel you want to read")
    async def smart_search(self, interaction: discord.Interaction, prompt: str) -> None:
        lower = prompt.lower()

        detected_status: Optional[str] = None
        if "completed" in lower or "finished" in lower:
            detected_status = ReadingStatus.COMPLETED.value
        elif "reading" in lower or "ongoing" in lower:
            detected_status = ReadingStatus.READING.value
        elif "planned" in lower or "to read" in lower or "queue" in lower:
            detected_status = ReadingStatus.PLANNED.value

        detected_tag: Optional[str] = None
        for g in GENRE_LIST:
            if g.lower() in lower:
                detected_tag = g
                break
        if not detected_tag:
            for t in THEME_LIST:
                if t.lower() in lower:
                    detected_tag = t
                    break
        if not detected_tag and any(k in lower for k in ("rich", "wealth", "billionaire", "tycoon")):
            detected_tag = "Wealth Protagonist"

        filler = {
            "show", "me", "find", "completed", "finished", "reading", "ongoing",
            "planned", "novels", "novel", "with", "and", "the", "a", "about",
            "rich", "protagonist", "protagonists", "tagged", "genre", "theme",
        }
        if detected_tag:
            filler.update(w.lower() for w in detected_tag.split())
        if detected_status:
            filler.update(w.lower() for w in detected_status.split())

        residual_tokens = [
            tok for tok in re.findall(r"[a-z0-9]+", lower) if tok not in filler and len(tok) > 2
        ]
        residual_query = " ".join(residual_tokens) if residual_tokens else None

        novels, total = await self.bot.db.list_novels(
            query=residual_query,
            reading_status=detected_status,
            tag=detected_tag,
            limit=10,
        )

        if not novels:
            await interaction.response.send_message(
                embed=build_error_embed(
                    "No Smart Search Matches",
                    f"No novels matched **{prompt}**\n"
                    f"• Parsed Status: `{detected_status or 'Any'}`\n"
                    f"• Parsed Tag: `{detected_tag or 'Any'}`\n"
                    f"• Keywords: `{residual_query or 'None'}`",
                    hint="Try broadening your terms or use `/novel search <keyword>`.",
                ),
                ephemeral=True,
            )
            return

        lines = [
            f"`#{n.id}` {'⭐ ' if n.is_favorite else ''}**{n.title}** — `{n.reading_status}` • `{n.content_rating}` • Ch. {n.latest_chapter}"
            for n in novels
        ]
        embed = discord.Embed(
            title=f"🧠 Smart Search Results ({total} match{'es' if total != 1 else ''})",
            description=(
                f"**Parsed Filters:** Status=`{detected_status or 'Any'}` • "
                f"Tag=`{detected_tag or 'Any'}` • Keywords=`{residual_query or 'None'}`\n\n"
                + "\n".join(lines)
            ),
            color=BRAND_COLORS["violet"],
        )
        embed.set_footer(text="Use /novel info <id> to inspect covers, synopsis, and mirror links")
        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: CelestialArchiveBot) -> None:
    await bot.add_cog(CommunityCog(bot))