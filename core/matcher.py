from __future__ import annotations

import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

from rapidfuzz import fuzz

from core.database import DatabaseManager
from core.models import MatchCandidate, NovelRecord
from core.utils import ParsedNovelURL, normalize_title


@dataclass
class ResolutionOutcome:
    action: str  # "EXACT_URL" | "AUTO_ATTACH" | "NEEDS_REVIEW" | "CREATE_NEW"
    novel: Optional[NovelRecord] = None
    candidates: Optional[List[MatchCandidate]] = None
    confidence: float = 0.0
    reason: str = ""
    elapsed_ms: float = 0.0


class NovelMatcher:
    """
    3-tier duplicate resolution engine:
      Tier 1 (1.00): Exact canonical URL lookup in novel_mirrors.
      Tier 2 (0.98): Exact normalized title/alias match (+ author confirmation when available).
      Tier 3 (0.80 - 0.97): RapidFuzz token-sort similarity with anti-collision thresholds.
    """

    AUTO_MERGE_THRESHOLD = 92.0
    REVIEW_THRESHOLD = 80.0

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    async def resolve(
        self,
        parsed_url: ParsedNovelURL,
        scraped_title: Optional[str] = None,
        scraped_author: Optional[str] = None,
        scraped_aliases: Optional[List[str]] = None,
    ) -> ResolutionOutcome:
        t0 = time.perf_counter()

        # Tier 1: Exact canonical URL check
        existing_by_url = await self.db.get_novel_by_canonical_url(parsed_url.canonical_url)
        if existing_by_url:
            return ResolutionOutcome(
                action="EXACT_URL",
                novel=existing_by_url,
                confidence=100.0,
                reason="Exact canonical URL match",
                elapsed_ms=round((time.perf_counter() - t0) * 1000, 2),
            )

        candidate_titles: List[str] = []
        for t in [scraped_title, parsed_url.inferred_title] + (scraped_aliases or []):
            if t and t.strip() and t.strip() not in candidate_titles:
                candidate_titles.append(t.strip())

        norm_queries: List[Tuple[str, str]] = []
        for orig in candidate_titles:
            normed = normalize_title(orig)
            if normed:
                norm_queries.append((orig, normed))

        if not norm_queries:
            return ResolutionOutcome(
                action="CREATE_NEW",
                confidence=0.0,
                reason="No normalizable title extracted",
                elapsed_ms=round((time.perf_counter() - t0) * 1000, 2),
            )

        all_candidates = await self.db.get_all_matching_candidates()
        if not all_candidates:
            return ResolutionOutcome(
                action="CREATE_NEW",
                confidence=0.0,
                reason="Library catalog is empty",
                elapsed_ms=round((time.perf_counter() - t0) * 1000, 2),
            )

        norm_author = normalize_title(scraped_author or "")
        scored_matches: List[MatchCandidate] = []

        for row in all_candidates:
            novel_id = int(row["id"])
            row_title = row["title"]
            row_slug = row["canonical_slug"]
            row_author = normalize_title(row.get("author") or "")

            raw_aliases = (row.get("norm_aliases") or "").split("||")
            target_norms = [a for a in raw_aliases if a]
            norm_row_title = normalize_title(row_title)
            if norm_row_title and norm_row_title not in target_norms:
                target_norms.append(norm_row_title)

            best_score = 0.0
            best_reason = ""
            best_q = ""
            best_t = ""
            author_confirmed = bool(norm_author and row_author and norm_author == row_author)

            for orig_q, q_norm in norm_queries:
                for t_norm in target_norms:
                    if q_norm == t_norm:
                        if norm_author and row_author and norm_author != row_author:
                            score = 88.0
                            reason = "Exact normalized title match but conflicting author"
                        else:
                            score = 98.0
                            reason = "Exact normalized title/alias match"
                    else:
                        score = float(fuzz.token_sort_ratio(q_norm, t_norm))
                        if norm_author and row_author:
                            if norm_author == row_author and score >= 82.0:
                                score = min(97.0, score + 6.0)
                                reason = f"Fuzzy title ({score:.1f}%) + matching author"
                            elif norm_author != row_author and score >= 85.0:
                                score = min(89.0, score)
                                reason = f"High title similarity ({score:.1f}%) with different author"
                            else:
                                reason = f"Token similarity ({score:.1f}%)"
                        else:
                            reason = f"Token similarity ({score:.1f}%)"

                    if score > best_score:
                        best_score = score
                        best_reason = reason
                        best_q = orig_q
                        best_t = t_norm

            if best_score >= self.REVIEW_THRESHOLD:
                scored_matches.append(
                    MatchCandidate(
                        novel_id=novel_id,
                        title=row_title,
                        canonical_slug=row_slug,
                        score=round(best_score, 2),
                        reason=best_reason,
                        matched_query=best_q,
                        matched_target=best_t,
                        author_match=author_confirmed,
                    )
                )

        elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)

        if not scored_matches:
            return ResolutionOutcome(
                action="CREATE_NEW",
                confidence=0.0,
                reason="No matching candidates above review threshold",
                elapsed_ms=elapsed_ms,
            )

        scored_matches.sort(key=lambda c: c.score, reverse=True)
        top = scored_matches[0]

        # Tier 2 / High-Confidence Auto-Attach
        if top.score >= self.AUTO_MERGE_THRESHOLD:
            matched_novel = await self.db.get_novel_by_id(top.novel_id)
            if matched_novel:
                return ResolutionOutcome(
                    action="AUTO_ATTACH",
                    novel=matched_novel,
                    candidates=scored_matches[:3],
                    confidence=top.score,
                    reason=top.reason,
                    elapsed_ms=elapsed_ms,
                )

        # Tier 3: Flag for human/curator review (80.0 - 91.9)
        return ResolutionOutcome(
            action="NEEDS_REVIEW",
            candidates=scored_matches[:3],
            confidence=top.score,
            reason=f"Potential duplicate of '{top.title}' ({top.score:.1f}% - {top.reason})",
            elapsed_ms=elapsed_ms,
        )