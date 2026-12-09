from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import os
import secrets
import sqlite3
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

import discord
from fastapi import Depends, FastAPI, Form, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from passlib.hash import bcrypt
from pydantic import BaseModel, Field

from config.logging_config import clear_log_context, set_log_context
from core.models import (
    CONTENT_RATING_LIST,
    GENRE_LIST,
    ORIGIN_LANGUAGE_LIST,
    READING_STATUS_LIST,
    SERVER_TAXONOMY,
    THEME_LIST,
)
from core.utils import is_safe_public_http_url

if TYPE_CHECKING:
    from bot import CelestialArchiveBot

logger = logging.getLogger("celestial.web")

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"

SESSION_COOKIE_NAME = "celestial_session"
SESSION_MAX_AGE_SEC = 60 * 60 * 12  # 12 hours
MAX_LOGIN_ATTEMPTS = 5
LOCKOUT_DURATION_SEC = 15 * 60  # 15 minutes


# -----------------------------------------------------------------------------
# Pydantic Request Payloads
# -----------------------------------------------------------------------------


class NovelCreatePayload(BaseModel):
    url: str = Field(..., min_length=8, max_length=1000)
    title: Optional[str] = Field(default=None, max_length=250)


class NovelUpdatePayload(BaseModel):
    title: Optional[str] = Field(default=None, max_length=250)
    author: Optional[str] = Field(default=None, max_length=150)
    synopsis: Optional[str] = Field(default=None, max_length=4000)
    cover_url: Optional[str] = Field(default=None, max_length=1000)
    primary_url: Optional[str] = Field(default=None, max_length=1000)
    origin_language: Optional[str] = None
    reading_status: Optional[str] = None
    content_rating: Optional[str] = None
    latest_chapter: Optional[int] = Field(default=None, ge=0)
    total_chapters: Optional[int] = Field(default=None, ge=0)
    is_favorite: Optional[bool] = None
    needs_review: Optional[bool] = None
    has_dedicated_channel: Optional[bool] = None
    track_updates: Optional[bool] = None
    metadata_locked: Optional[bool] = None
    genres: Optional[List[str]] = None
    themes: Optional[List[str]] = None
    aliases: Optional[List[str]] = None
    sync_discord: bool = True


class MirrorUpdatePayload(BaseModel):
    url: str = Field(..., min_length=8, max_length=1000)
    sync_discord: bool = True


class BulkClassifyPayload(BaseModel):
    novel_ids: List[int] = Field(..., min_length=1, max_length=100)
    reading_status: Optional[str] = None
    content_rating: Optional[str] = None
    is_favorite: Optional[bool] = None
    needs_review: Optional[bool] = None
    add_genres: Optional[List[str]] = None
    add_themes: Optional[List[str]] = None
    sync_discord: bool = True


class MergeNovelsPayload(BaseModel):
    source_id: int
    target_id: int
    sync_discord: bool = True


class IgnoreDuplicatePayload(BaseModel):
    novel_id_a: int
    novel_id_b: int


class GuildConfigPayload(BaseModel):
    auto_scan_enabled: Optional[bool] = None
    max_dedicated_channels: Optional[int] = Field(default=None, ge=1, le=50)


# -----------------------------------------------------------------------------
# Application Factory
# -----------------------------------------------------------------------------


def create_web_app(bot: CelestialArchiveBot) -> FastAPI:
    app = FastAPI(
        title="Celestial Archive Pro",
        version=getattr(getattr(bot, "settings", None), "app_version", "3.0.0"),
        docs_url=None,
        redoc_url=None,
    )

    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

    secret_key = os.getenv("SESSION_SECRET_KEY", "").strip()
    if not secret_key or secret_key.startswith("replace_with_"):
        secret_key = secrets.token_hex(32)
        logger.warning(
            "SESSION_SECRET_KEY not set in .env; generated ephemeral runtime secret key."
        )

    serializer = URLSafeTimedSerializer(secret_key, salt="celestial-archive-auth-v2")
    cookie_secure = os.getenv("COOKIE_SECURE", "false").lower() == "true"
    admin_user = os.getenv("DASHBOARD_ADMIN_USER", "admin").strip()
    password_hash = os.getenv("DASHBOARD_PASSWORD_HASH", "").strip()

    if not password_hash:
        ephemeral_pass = secrets.token_urlsafe(14)
        password_hash = bcrypt.hash(ephemeral_pass)
        logger.warning(
            "DASHBOARD_PASSWORD_HASH is unset in .env! Generated one-time admin password for '%s': %s",
            admin_user,
            ephemeral_pass,
        )

    # IP-based brute-force tracking: {ip: [failed_count, lock_until_epoch]}
    failed_logins: Dict[str, List[float]] = {}

    @app.middleware("http")
    async def request_context_middleware(request: Request, call_next: Any) -> Response:
        req_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
        set_log_context(correlation_id=req_id)
        try:
            response = await call_next(request)
            response.headers["X-Request-ID"] = req_id
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = "SAMEORIGIN"
            response.headers["Referrer-Policy"] = "same-origin"
            return response
        finally:
            clear_log_context()

    def _get_client_ip(request: Request) -> str:
        return request.client.host if request.client else "127.0.0.1"

    def _verify_session(request: Request) -> Optional[Dict[str, str]]:
        token = request.cookies.get(SESSION_COOKIE_NAME)
        if not token:
            return None
        try:
            data = serializer.loads(token, max_age=SESSION_MAX_AGE_SEC)
            if isinstance(data, dict) and data.get("u") and data.get("csrf"):
                return data
        except (BadSignature, SignatureExpired):
            return None
        return None

    async def require_auth(request: Request) -> Dict[str, str]:
        session = _verify_session(request)
        if not session:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required",
            )
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            header_csrf = request.headers.get("X-CSRF-Token", "")
            if not header_csrf or not secrets.compare_digest(header_csrf, session["csrf"]):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Invalid or missing CSRF token",
                )
        return session

    def _validate_http_url(raw_url: str) -> str:
        clean = raw_url.strip()
        is_safe, reason = is_safe_public_http_url(clean)
        if not is_safe:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid or unsafe URL: {reason}",
            )
        return clean

    async def _replace_url_in_source_discord_message(
        old_url: Optional[str],
        new_url: str,
        discovered_message_id: Optional[str],
    ) -> bool:
        """
        If the original Discord message where this link was discovered was authored
        by the bot itself, edit that message in place to swap old_url -> new_url.
        (Discord API forbids editing messages authored by human users.)
        """
        if not old_url or not discovered_message_id or old_url == new_url or not bot.user:
            return False
        try:
            msg_id_int = int(discovered_message_id)
        except (TypeError, ValueError):
            return False

        for guild in bot.guilds:
            for channel in guild.text_channels:
                perms = channel.permissions_for(guild.me)
                if not perms.read_message_history:
                    continue
                try:
                    msg = await channel.fetch_message(msg_id_int)
                    if msg.author.id == bot.user.id and old_url in (msg.content or ""):
                        await msg.edit(content=msg.content.replace(old_url, new_url))
                        return True
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    continue
        return False

    # -------------------------------------------------------------------------
    # Health, Login & Dashboard HTML Views
    # -------------------------------------------------------------------------

    @app.get("/health")
    async def health_check() -> Dict[str, Any]:
        db_ok = await bot.db.is_healthy()
        bot_ok = bot.is_ready()
        return {
            "status": "ok" if (db_ok and bot_ok) else "degraded",
            "bot_ready": bot_ok,
            "db_ready": db_ok,
            "guilds": len(bot.guilds),
            "version": getattr(getattr(bot, "settings", None), "app_version", "3.0.0"),
        }

    @app.get("/login", response_class=HTMLResponse)
    async def login_page(request: Request) -> Response:
        if _verify_session(request):
            return RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": None, "admin_user_hint": admin_user},
        )

    @app.post("/login", response_class=HTMLResponse)
    async def login_submit(
        request: Request,
        username: str = Form(...),
        password: str = Form(...),
    ) -> Response:
        ip = _get_client_ip(request)
        now = time.time()
        record = failed_logins.get(ip, [0.0, 0.0])

        if record[1] > now:
            wait_mins = max(1, int((record[1] - now) / 60) + 1)
            return templates.TemplateResponse(
                request=request,
                name="login.html",
                context={
                    "error": f"Too many failed attempts. Locked out for {wait_mins} minute(s).",
                    "admin_user_hint": admin_user,
                },
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        user_ok = secrets.compare_digest(username.strip(), admin_user)
        pass_ok = False
        try:
            pass_ok = bcrypt.verify(password, password_hash)
        except Exception:
            pass_ok = False

        if not (user_ok and pass_ok):
            attempts = int(record[0]) + 1
            lock_until = now + LOCKOUT_DURATION_SEC if attempts >= MAX_LOGIN_ATTEMPTS else 0.0
            failed_logins[ip] = [float(attempts), lock_until]
            await bot.db.log_audit(
                actor_type="web_anonymous",
                actor_id=ip,
                action="LOGIN_FAILED",
                entity_type="auth",
                entity_id=username.strip()[:64],
            )
            return templates.TemplateResponse(
                request=request,
                name="login.html",
                context={
                    "error": "Invalid credentials.",
                    "admin_user_hint": admin_user,
                },
                status_code=status.HTTP_401_UNAUTHORIZED,
            )

        failed_logins.pop(ip, None)
        csrf_token = secrets.token_hex(24)
        signed_cookie = serializer.dumps({"u": admin_user, "csrf": csrf_token})

        await bot.db.log_audit(
            actor_type="dashboard_admin",
            actor_id=admin_user,
            action="LOGIN_SUCCESS",
            entity_type="auth",
            entity_id=ip,
        )

        response = RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=signed_cookie,
            max_age=SESSION_MAX_AGE_SEC,
            httponly=True,
            samesite="strict",
            secure=cookie_secure,
        )
        return response

    @app.post("/logout")
    async def logout(session: Dict[str, str] = Depends(require_auth)) -> JSONResponse:
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(SESSION_COOKIE_NAME)
        return resp

    @app.get("/", response_class=HTMLResponse)
    async def dashboard_page(request: Request) -> Response:
        session = _verify_session(request)
        if not session:
            return RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)
        return templates.TemplateResponse(
            request=request,
            name="dashboard.html",
            context={
                "username": session["u"],
                "csrf_token": session["csrf"],
                "statuses": READING_STATUS_LIST,
                "ratings": CONTENT_RATING_LIST,
                "languages": ORIGIN_LANGUAGE_LIST,
                "genres": GENRE_LIST,
                "themes": THEME_LIST,
            },
        )

    # -------------------------------------------------------------------------
    # Analytics & Discovery Endpoints
    # -------------------------------------------------------------------------

    @app.get("/api/overview")
    async def api_overview(session: Dict[str, str] = Depends(require_auth)) -> Dict[str, Any]:
        stats = await bot.db.get_analytics_summary()
        jobs = await bot.db.list_recent_jobs(limit=10)
        logs = await bot.db.list_audit_logs(limit=15)
        db_ok = await bot.db.is_healthy()
        guilds = [
            {
                "id": str(g.id),
                "name": g.name,
                "member_count": g.member_count,
                "channel_count": len(g.channels),
            }
            for g in bot.guilds
        ]
        return {
            "stats": stats,
            "recent_jobs": jobs,
            "recent_logs": logs,
            "guilds": guilds,
            "bot_ready": bot.is_ready(),
            "db_ready": db_ok,
        }

    # -------------------------------------------------------------------------
    # Novel CRUD, FTS5 Search, Bulk Classification & Triage
    # -------------------------------------------------------------------------

    @app.get("/api/novels")
    async def api_list_novels(
        q: Optional[str] = None,
        status: Optional[str] = None,
        rating: Optional[str] = None,
        tag: Optional[str] = None,
        domain: Optional[str] = None,
        favorite: Optional[bool] = None,
        needs_review: Optional[bool] = None,
        sort: str = "updated_desc",
        page: int = 1,
        limit: int = 25,
        session: Dict[str, str] = Depends(require_auth),
    ) -> Dict[str, Any]:
        safe_limit = min(max(1, limit), 100)
        safe_page = max(1, page)
        novels, total = await bot.db.list_novels(
            query=q,
            reading_status=status,
            content_rating=rating,
            tag=tag,
            domain=domain,
            is_favorite=favorite,
            needs_review=needs_review,
            sort_by=sort,
            page=safe_page,
            limit=safe_limit,
        )
        return {
            "items": [n.to_dict() for n in novels],
            "total": total,
            "page": safe_page,
            "limit": safe_limit,
            "pages": max(1, (total + safe_limit - 1) // safe_limit),
        }

    @app.get("/api/novels/{novel_id}")
    async def api_get_novel(
        novel_id: int, session: Dict[str, str] = Depends(require_auth)
    ) -> Dict[str, Any]:
        novel = await bot.db.get_novel_by_id(novel_id)
        if not novel:
            raise HTTPException(status_code=404, detail="Novel not found")
        return novel.to_dict()

    @app.post("/api/novels")
    async def api_create_novel(
        payload: NovelCreatePayload, session: Dict[str, str] = Depends(require_auth)
    ) -> Dict[str, Any]:
        clean_url = _validate_http_url(payload.url)
        scanner_cog = bot.get_cog("NovelScannerCog")
        if scanner_cog is None:
            raise HTTPException(status_code=503, detail="Scanner cog unavailable")

        default_guild = bot.guilds[0].id if bot.guilds else None
        novel = await scanner_cog.process_single_url(  # type: ignore[attr-defined]
            raw_url=clean_url,
            guild_id=default_guild,
            user_id=f"web:{session['u']}",
        )
        if not novel:
            raise HTTPException(status_code=400, detail="Invalid, blacklisted, or unsupported novel URL")

        if payload.title and payload.title.strip() and novel.id is not None:
            novel = (
                await bot.db.update_novel(
                    novel.id, {"title": payload.title.strip(), "metadata_locked": True}
                )
                or novel
            )
            for g in bot.guilds:
                await bot.publisher.sync_novel_to_guild(g.id, novel)

        await bot.db.log_audit(
            actor_type="dashboard_admin",
            actor_id=session["u"],
            action="WEB_ADD_NOVEL",
            entity_type="novel",
            entity_id=str(novel.id),
            diff={"url": clean_url},
        )
        return novel.to_dict()

    @app.patch("/api/novels/{novel_id}")
    async def api_update_novel(
        novel_id: int,
        payload: NovelUpdatePayload,
        session: Dict[str, str] = Depends(require_auth),
    ) -> Dict[str, Any]:
        existing = await bot.db.get_novel_by_id(novel_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Novel not found")

        updates = payload.model_dump(exclude_unset=True, exclude={"sync_discord", "primary_url"})
        if "reading_status" in updates and updates["reading_status"] not in READING_STATUS_LIST:
            raise HTTPException(status_code=400, detail="Invalid reading_status")
        if "content_rating" in updates and updates["content_rating"] not in CONTENT_RATING_LIST:
            raise HTTPException(status_code=400, detail="Invalid content_rating")
        if "cover_url" in updates and updates["cover_url"]:
            updates["cover_url"] = _validate_http_url(str(updates["cover_url"]))

        url_swap_result = None
        if payload.primary_url is not None and payload.primary_url.strip():
            clean_url = _validate_http_url(payload.primary_url)
            current_primary = existing.mirrors[0].canonical_url if existing.mirrors else None
            if clean_url != current_primary:
                try:
                    url_swap_result = await bot.db.replace_primary_mirror_url(novel_id, clean_url)
                except sqlite3.IntegrityError:
                    raise HTTPException(
                        status_code=409,
                        detail="That URL is already registered on another novel in your archive.",
                    )
                if url_swap_result:
                    updates["primary_url"] = clean_url

        updated = await bot.db.update_novel(novel_id, updates)
        await bot.db.log_audit(
            actor_type="dashboard_admin",
            actor_id=session["u"],
            action="WEB_UPDATE_NOVEL",
            entity_type="novel",
            entity_id=str(novel_id),
            diff=updates,
        )

        if payload.sync_discord and updated:
            for g in bot.guilds:
                await bot.publisher.sync_novel_to_guild(g.id, updated)
            if url_swap_result:
                old_url, new_url, discovered_msg_id = url_swap_result
                await _replace_url_in_source_discord_message(old_url, new_url, discovered_msg_id)

        return updated.to_dict() if updated else existing.to_dict()

    @app.delete("/api/novels/{novel_id}")
    async def api_delete_novel(
        novel_id: int, session: Dict[str, str] = Depends(require_auth)
    ) -> Dict[str, Any]:
        deleted = await bot.db.delete_novel(novel_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Novel not found")
        await bot.db.log_audit(
            actor_type="dashboard_admin",
            actor_id=session["u"],
            action="WEB_DELETE_NOVEL",
            entity_type="novel",
            entity_id=str(novel_id),
        )
        return {"ok": True, "deleted_id": novel_id}

    @app.post("/api/novels/bulk-classify")
    async def api_bulk_classify(
        payload: BulkClassifyPayload, session: Dict[str, str] = Depends(require_auth)
    ) -> Dict[str, Any]:
        if payload.reading_status and payload.reading_status not in READING_STATUS_LIST:
            raise HTTPException(status_code=400, detail="Invalid reading_status")
        if payload.content_rating and payload.content_rating not in CONTENT_RATING_LIST:
            raise HTTPException(status_code=400, detail="Invalid content_rating")

        updated_count = 0
        for nid in payload.novel_ids:
            novel = await bot.db.get_novel_by_id(nid)
            if not novel:
                continue
            updates: Dict[str, Any] = {}
            if payload.reading_status is not None:
                updates["reading_status"] = payload.reading_status
            if payload.content_rating is not None:
                updates["content_rating"] = payload.content_rating
            if payload.is_favorite is not None:
                updates["is_favorite"] = payload.is_favorite
            if payload.needs_review is not None:
                updates["needs_review"] = payload.needs_review
                if not payload.needs_review:
                    updates["review_reason"] = None
            if payload.add_genres:
                updates["genres"] = sorted(set(novel.genres + payload.add_genres))
            if payload.add_themes:
                updates["themes"] = sorted(set(novel.themes + payload.add_themes))

            refreshed = await bot.db.update_novel(nid, updates)
            if refreshed:
                updated_count += 1
                if payload.sync_discord:
                    for g in bot.guilds:
                        await bot.publisher.sync_novel_to_guild(g.id, refreshed)

        await bot.db.log_audit(
            actor_type="dashboard_admin",
            actor_id=session["u"],
            action="WEB_BULK_CLASSIFY",
            entity_type="novel_batch",
            entity_id=",".join(str(i) for i in payload.novel_ids[:20]),
            diff={"count": updated_count},
        )
        return {"ok": True, "updated_count": updated_count}

    @app.post("/api/novels/merge")
    async def api_merge_novels(
        payload: MergeNovelsPayload, session: Dict[str, str] = Depends(require_auth)
    ) -> Dict[str, Any]:
        merged = await bot.db.merge_novels(payload.source_id, payload.target_id)
        if not merged:
            raise HTTPException(status_code=400, detail="Invalid source or target novel ID")
        await bot.db.log_audit(
            actor_type="dashboard_admin",
            actor_id=session["u"],
            action="WEB_MERGE_NOVELS",
            entity_type="novel",
            entity_id=str(payload.target_id),
            diff={"source_id": payload.source_id, "target_id": payload.target_id},
        )
        if payload.sync_discord:
            for g in bot.guilds:
                await bot.publisher.sync_novel_to_guild(g.id, merged)
        return merged.to_dict()

    @app.post("/api/novels/ignore-duplicate")
    async def api_ignore_duplicate(
        payload: IgnoreDuplicatePayload, session: Dict[str, str] = Depends(require_auth)
    ) -> Dict[str, Any]:
        await bot.db.ignore_duplicate_pair(payload.novel_id_a, payload.novel_id_b)
        await bot.db.update_novel(
            payload.novel_id_a, {"needs_review": False, "review_reason": None}
        )
        await bot.db.log_audit(
            actor_type="dashboard_admin",
            actor_id=session["u"],
            action="WEB_IGNORE_DUPLICATE",
            entity_type="novel",
            entity_id=str(payload.novel_id_a),
            diff={"ignored_with": payload.novel_id_b},
        )
        return {"ok": True}

    @app.post("/api/mirrors/{mirror_id}/set-primary")
    async def api_set_primary_mirror(
        mirror_id: int, session: Dict[str, str] = Depends(require_auth)
    ) -> Dict[str, Any]:
        cur = await bot.db.conn.execute(
            "SELECT novel_id FROM novel_mirrors WHERE id = ?", (mirror_id,)
        )
        row = await cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Mirror not found")
        novel_id = int(row["novel_id"])
        await bot.db.conn.execute(
            "UPDATE novel_mirrors SET is_primary = 0 WHERE novel_id = ?", (novel_id,)
        )
        await bot.db.conn.execute(
            "UPDATE novel_mirrors SET is_primary = 1, priority_rank = 1 WHERE id = ?", (mirror_id,)
        )
        await bot.db.conn.commit()
        updated = await bot.db.get_novel_by_id(novel_id)
        if updated:
            for g in bot.guilds:
                await bot.publisher.sync_novel_to_guild(g.id, updated)
        return {"ok": True, "novel": updated.to_dict() if updated else None}

    @app.patch("/api/mirrors/{mirror_id}")
    async def api_update_mirror(
        mirror_id: int,
        payload: MirrorUpdatePayload,
        session: Dict[str, str] = Depends(require_auth),
    ) -> Dict[str, Any]:
        clean_url = _validate_http_url(payload.url)
        try:
            res = await bot.db.update_mirror_url(mirror_id, clean_url)
        except sqlite3.IntegrityError:
            raise HTTPException(
                status_code=409,
                detail="That URL already exists on another mirror entry.",
            )
        if not res:
            raise HTTPException(status_code=404, detail="Mirror not found")

        novel_id, old_url, new_url, discovered_msg_id = res
        await bot.db.log_audit(
            actor_type="dashboard_admin",
            actor_id=session["u"],
            action="WEB_UPDATE_MIRROR_URL",
            entity_type="mirror",
            entity_id=str(mirror_id),
            diff={"old_url": old_url, "new_url": new_url},
        )
        updated = await bot.db.get_novel_by_id(novel_id)
        if payload.sync_discord and updated:
            for g in bot.guilds:
                await bot.publisher.sync_novel_to_guild(g.id, updated)
            await _replace_url_in_source_discord_message(old_url, new_url, discovered_msg_id)
        return {"ok": True, "novel": updated.to_dict() if updated else None}

    @app.delete("/api/mirrors/{mirror_id}")
    async def api_delete_mirror(
        mirror_id: int, session: Dict[str, str] = Depends(require_auth)
    ) -> Dict[str, Any]:
        novel_id = await bot.db.delete_mirror(mirror_id)
        if novel_id is None:
            raise HTTPException(status_code=404, detail="Mirror not found")
        await bot.db.log_audit(
            actor_type="dashboard_admin",
            actor_id=session["u"],
            action="WEB_DELETE_MIRROR",
            entity_type="mirror",
            entity_id=str(mirror_id),
        )
        updated = await bot.db.get_novel_by_id(novel_id)
        if updated:
            for g in bot.guilds:
                await bot.publisher.sync_novel_to_guild(g.id, updated)
        return {"ok": True, "novel": updated.to_dict() if updated else None}

    # -------------------------------------------------------------------------
    # Discord Guild Management, Server Builder Studio & Backups
    # -------------------------------------------------------------------------

    @app.get("/api/guilds/{guild_id}/builder-preview")
    async def api_builder_preview(
        guild_id: int, session: Dict[str, str] = Depends(require_auth)
    ) -> Dict[str, Any]:
        guild = bot.get_guild(guild_id)
        if not guild:
            raise HTTPException(status_code=404, detail="Guild not found")
        report = await bot.builder.preview_build(guild)
        cfg = await bot.db.get_guild_config(str(guild_id))
        return {
            "report": report.to_dict(),
            "config": cfg,
            "taxonomy": SERVER_TAXONOMY,
        }

    @app.post("/api/guilds/{guild_id}/builder-apply")
    async def api_builder_apply(
        guild_id: int, session: Dict[str, str] = Depends(require_auth)
    ) -> Dict[str, Any]:
        guild = bot.get_guild(guild_id)
        if not guild:
            raise HTTPException(status_code=404, detail="Guild not found")
        report = await bot.builder.apply_build(guild, actor_id=f"web:{session['u']}")
        return {"report": report.to_dict()}

    @app.patch("/api/guilds/{guild_id}/config")
    async def api_update_guild_config(
        guild_id: int,
        payload: GuildConfigPayload,
        session: Dict[str, str] = Depends(require_auth),
    ) -> Dict[str, Any]:
        cfg = await bot.db.update_guild_config(
            str(guild_id),
            auto_scan_enabled=payload.auto_scan_enabled,
            max_dedicated_channels=payload.max_dedicated_channels,
        )
        await bot.db.log_audit(
            actor_type="dashboard_admin",
            actor_id=session["u"],
            action="WEB_UPDATE_GUILD_CONFIG",
            entity_type="guild",
            entity_id=str(guild_id),
            diff=cfg,
        )
        return cfg

    @app.post("/api/guilds/{guild_id}/sync-all")
    async def api_sync_guild_all(
        guild_id: int, session: Dict[str, str] = Depends(require_auth)
    ) -> Dict[str, Any]:
        guild = bot.get_guild(guild_id)
        if not guild:
            raise HTTPException(status_code=404, detail="Guild not found")
        novels, _ = await bot.db.list_novels(limit=100)
        mutations = 0
        for n in novels:
            mutations += await bot.publisher.sync_novel_to_guild(guild.id, n)
        return {"ok": True, "mutations": mutations}

    @app.post("/api/ops/backup")
    async def api_trigger_backup(session: Dict[str, str] = Depends(require_auth)) -> Dict[str, Any]:
        backup_dir = os.getenv("BACKUP_DIR", "backups")
        retention = int(os.getenv("BACKUP_RETENTION_DAYS", "7"))
        snap = await asyncio.to_thread(bot.db.create_backup_snapshot, backup_dir, retention)
        await bot.db.log_audit(
            actor_type="dashboard_admin",
            actor_id=session["u"],
            action="WEB_DB_BACKUP",
            entity_type="database",
            entity_id=snap,
        )
        return {"ok": True, "backup_path": snap}

    @app.get("/api/export/{fmt}")
    async def api_export_catalog(
        fmt: str, session: Dict[str, str] = Depends(require_auth)
    ) -> Response:
        novels, _ = await bot.db.list_novels(limit=5000)
        if fmt == "json":
            payload = json.dumps([n.to_dict() for n in novels], indent=2, ensure_ascii=False)
            return Response(
                content=payload,
                media_type="application/json",
                headers={"Content-Disposition": "attachment; filename=celestial_archive_export.json"},
            )
        if fmt == "csv":
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(
                [
                    "id",
                    "title",
                    "author",
                    "reading_status",
                    "content_rating",
                    "latest_chapter",
                    "is_favorite",
                    "track_updates",
                    "genres",
                    "themes",
                    "primary_url",
                ]
            )
            for n in novels:
                primary_url = n.mirrors[0].canonical_url if n.mirrors else ""
                writer.writerow(
                    [
                        n.id,
                        n.title,
                        n.author or "",
                        n.reading_status,
                        n.content_rating,
                        n.latest_chapter,
                        int(n.is_favorite),
                        int(n.track_updates),
                        "|".join(n.genres),
                        "|".join(n.themes),
                        primary_url,
                    ]
                )
            return StreamingResponse(
                iter([buf.getvalue()]),
                media_type="text/csv",
                headers={"Content-Disposition": "attachment; filename=celestial_archive_export.csv"},
            )
        raise HTTPException(status_code=400, detail="Supported formats: json, csv")

    return app