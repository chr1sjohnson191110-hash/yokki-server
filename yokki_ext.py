import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel

STREAK_MILESTONES = [5, 10, 30, 50, 100, 200, 300, 365, 400, 500, 600, 650, 730, 800, 900, 1000]
ALLOWED_CHAT_THEMES = {"default", "neon", "pastel", "midnight", "sunset", "emerald", "rose"}
ALLOWED_IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
ALLOWED_VIDEO_EXT = {".mp4", ".webm", ".mov", ".m4v", ".ogg"}
MAX_SNAP_IMAGE_BYTES = 15 * 1024 * 1024
MAX_SNAP_VIDEO_BYTES = 80 * 1024 * 1024
MAX_BG_IMAGE_BYTES = 10 * 1024 * 1024
MAX_POST_CHARS = 3000

PET_CATALOG_SEED = [
    ("scarf_5", "Khăn quàng lửa", "outfit", 5, "scarf", "#f97316"),
    ("hoodie_10", "Hoodie năng động", "outfit", 10, "shirt", "#3b82f6"),
    ("jacket_30", "Áo khoác bóng đêm", "outfit", 30, "shield", "#6366f1"),
    ("hero_cape_100", "Áo choàng chiến binh", "outfit", 100, "flame", "#ef4444"),
    ("royal_robe_365", "Lễ phục 1 năm", "outfit", 365, "crown", "#eab308"),
    ("legend_armor_1000", "Giáp huyền thoại 1000", "outfit", 1000, "sparkles", "#ec4899"),
    ("spark_pin_5", "Ghim tia lửa", "accessory", 5, "zap", "#fb923c"),
    ("sunglasses_50", "Kính râm cool", "accessory", 50, "glasses", "#0ea5e9"),
    ("headphones_200", "Tai nghe gaming", "accessory", 200, "headphones", "#8b5cf6"),
    ("halo_300", "Vòng hào quang", "accessory", 300, "sun", "#facc15"),
    ("crown_500", "Vương miện vàng", "accessory", 500, "crown", "#f59e0b"),
    ("star_wings_730", "Cánh sao 2 năm", "accessory", 730, "feather", "#38bdf8"),
    ("diamond_aura_900", "Hào quang kim cương", "accessory", 900, "gem", "#e879f9"),
]

EXT_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS user_blocks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    blocker_id INTEGER NOT NULL,
    blocked_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(blocker_id, blocked_id)
);

CREATE TABLE IF NOT EXISTS user_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reporter_id INTEGER NOT NULL,
    target_user_id INTEGER,
    target_type TEXT NOT NULL DEFAULT 'user',
    target_id INTEGER,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS profile_views (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_user_id INTEGER NOT NULL,
    viewer_id INTEGER NOT NULL,
    viewed_day TEXT NOT NULL,
    viewed_at TEXT NOT NULL,
    UNIQUE(profile_user_id, viewer_id, viewed_day)
);

CREATE TABLE IF NOT EXISTS user_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    content TEXT NOT NULL,
    mood TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS instant_snaps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    media_url TEXT NOT NULL,
    media_type TEXT NOT NULL DEFAULT 'image',
    caption TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    is_deleted INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS chat_settings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    peer_id INTEGER NOT NULL,
    nickname TEXT DEFAULT '',
    custom_title TEXT DEFAULT '',
    bg_url TEXT DEFAULT '',
    theme TEXT NOT NULL DEFAULT 'default',
    is_pinned INTEGER NOT NULL DEFAULT 0,
    is_muted INTEGER NOT NULL DEFAULT 0,
    hidden_at TEXT DEFAULT '',
    updated_at TEXT NOT NULL,
    UNIQUE(user_id, peer_id)
);

CREATE TABLE IF NOT EXISTS chat_groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    avatar_url TEXT DEFAULT '',
    bg_url TEXT DEFAULT '',
    theme TEXT NOT NULL DEFAULT 'default',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_group_members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    nickname TEXT DEFAULT '',
    role TEXT NOT NULL DEFAULT 'member',
    is_pinned INTEGER NOT NULL DEFAULT 0,
    is_muted INTEGER NOT NULL DEFAULT 0,
    joined_at TEXT NOT NULL,
    UNIQUE(group_id, user_id)
);

CREATE TABLE IF NOT EXISTS chat_group_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id INTEGER NOT NULL,
    sender_id INTEGER NOT NULL,
    content TEXT NOT NULL,
    attachment_url TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS call_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    caller_id INTEGER NOT NULL,
    callee_id INTEGER NOT NULL,
    call_type TEXT NOT NULL DEFAULT 'audio',
    status TEXT NOT NULL DEFAULT 'ringing',
    started_at TEXT NOT NULL,
    ended_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS streak_stories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pair_id TEXT NOT NULL,
    milestone INTEGER NOT NULL,
    author_id INTEGER NOT NULL,
    partner_id INTEGER NOT NULL,
    caption TEXT DEFAULT '',
    media_url TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS streak_pets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pair_id TEXT NOT NULL UNIQUE,
    pet_name TEXT NOT NULL DEFAULT 'Mochi Lửa',
    pet_species TEXT NOT NULL DEFAULT 'cat',
    level INTEGER NOT NULL DEFAULT 1,
    outfit_code TEXT DEFAULT '',
    accessory_code TEXT DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pet_catalog (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    slot TEXT NOT NULL,
    min_streak INTEGER NOT NULL DEFAULT 5,
    icon TEXT DEFAULT '',
    color TEXT DEFAULT '#f97316'
);

CREATE TABLE IF NOT EXISTS pet_inventory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pair_id TEXT NOT NULL,
    item_code TEXT NOT NULL,
    unlocked_at TEXT NOT NULL,
    UNIQUE(pair_id, item_code)
);

CREATE TABLE IF NOT EXISTS birthday_notified (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    target_user_id INTEGER NOT NULL,
    year_str TEXT NOT NULL,
    UNIQUE(user_id, target_user_id, year_str)
);
"""


def _pair_id(a: int, b: int) -> str:
    lo, hi = (a, b) if a < b else (b, a)
    return f"{lo}_{hi}"


def _vn_now_iso(offset_hours: int = 0) -> str:
    tz = timezone(timedelta(hours=7))
    return (datetime.now(tz) + timedelta(hours=offset_hours)).isoformat()


def _safe_ext(filename: str) -> str:
    return Path(filename or "").suffix.lower()


def _get_table_cols(conn, table: str, use_postgres: bool) -> list[str]:
    if use_postgres:
        rows = conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = ?",
            (table,),
        ).fetchall()
        return [r[0] for r in rows]
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def init_ext_db(get_db, use_postgres: bool):
    conn = get_db()
    try:
        conn.executescript(EXT_SCHEMA_SQL)
        alter_map = {
            "users": {
                "is_private": "ALTER TABLE users ADD COLUMN is_private INTEGER NOT NULL DEFAULT 0",
                "hide_online": "ALTER TABLE users ADD COLUMN hide_online INTEGER NOT NULL DEFAULT 0",
                "hide_read_receipt": "ALTER TABLE users ADD COLUMN hide_read_receipt INTEGER NOT NULL DEFAULT 0",
                "birthday": "ALTER TABLE users ADD COLUMN birthday TEXT DEFAULT ''",
                "show_birthday": "ALTER TABLE users ADD COLUMN show_birthday INTEGER NOT NULL DEFAULT 1",
            },
            "posts": {
                "mood": "ALTER TABLE posts ADD COLUMN mood TEXT DEFAULT ''",
                "checkin": "ALTER TABLE posts ADD COLUMN checkin TEXT DEFAULT ''",
                "extra_media_json": "ALTER TABLE posts ADD COLUMN extra_media_json TEXT DEFAULT '[]'",
                "repost_of_id": "ALTER TABLE posts ADD COLUMN repost_of_id INTEGER",
            },
        }
        for table, additions in alter_map.items():
            cols = _get_table_cols(conn, table, use_postgres)
            for col_name, ddl in additions.items():
                if col_name not in cols:
                    conn.execute(ddl)
        for item in PET_CATALOG_SEED:
            conn.execute(
                "INSERT OR IGNORE INTO pet_catalog (code, name, slot, min_streak, icon, color) VALUES (?, ?, ?, ?, ?, ?)",
                item,
            )
        conn.commit()
        print("[YOKKI EXT] Schema & seed ready", flush=True)
    except Exception as exc:
        print(f"[YOKKI EXT] Init error: {exc}", flush=True)
    finally:
        conn.close()


class PrivacyBody(BaseModel):
    is_private: Optional[bool] = None
    hide_online: Optional[bool] = None
    hide_read_receipt: Optional[bool] = None
    birthday: Optional[str] = None
    show_birthday: Optional[bool] = None


class PostMetaBody(BaseModel):
    privacy: Optional[str] = None
    mood: Optional[str] = None
    checkin: Optional[str] = None
    extra_media: Optional[list[str]] = None
    repost_of_id: Optional[int] = None


class ReportBody(BaseModel):
    target_user_id: Optional[int] = None
    target_type: str = "user"
    target_id: Optional[int] = None
    reason: str


class NoteBody(BaseModel):
    content: str
    mood: str = ""


class ChatSettingBody(BaseModel):
    nickname: Optional[str] = None
    custom_title: Optional[str] = None
    bg_url: Optional[str] = None
    theme: Optional[str] = None
    is_pinned: Optional[bool] = None
    is_muted: Optional[bool] = None
    hide_chat: Optional[bool] = None


class GroupCreateBody(BaseModel):
    name: str
    member_ids: list[int] = []


class GroupMemberBody(BaseModel):
    user_id: int


class GroupMsgBody(BaseModel):
    content: str
    attachment_url: str = ""


class PetUpdateBody(BaseModel):
    pet_name: Optional[str] = None
    pet_species: Optional[str] = None
    outfit_code: Optional[str] = None
    accessory_code: Optional[str] = None


class StreakStoryBody(BaseModel):
    milestone: int
    caption: str = ""
    media_url: str = ""


class CallLogBody(BaseModel):
    callee_id: int
    call_type: str = "audio"
    status: str = "ringing"


def _is_friend(conn, a: int, b: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM friendships WHERE status = 'accepted' AND ((user_id = ? AND friend_id = ?) OR (user_id = ? AND friend_id = ?)) LIMIT 1",
        (a, b, b, a),
    ).fetchone()
    return row is not None


def _is_blocked_either(conn, a: int, b: int) -> tuple[bool, bool]:
    by_me = conn.execute(
        "SELECT 1 FROM user_blocks WHERE blocker_id = ? AND blocked_id = ? LIMIT 1",
        (a, b),
    ).fetchone() is not None
    by_them = conn.execute(
        "SELECT 1 FROM user_blocks WHERE blocker_id = ? AND blocked_id = ? LIMIT 1",
        (b, a),
    ).fetchone() is not None
    return by_me, by_them


def _friend_ids(conn, uid: int) -> set[int]:
    rows = conn.execute(
        "SELECT user_id, friend_id FROM friendships WHERE status = 'accepted' AND (user_id = ? OR friend_id = ?)",
        (uid, uid),
    ).fetchall()
    out = set()
    for r in rows:
        out.add(r["friend_id"] if r["user_id"] == uid else r["user_id"])
    return out


def _unlocked_milestones(streak_count: int) -> list[int]:
    return [m for m in STREAK_MILESTONES if streak_count >= m]


def _pet_level_from_streak(streak_count: int) -> int:
    lvl = 1
    for m in STREAK_MILESTONES:
        if streak_count >= m:
            lvl += 1
    return lvl


def register_yokki_ext(
    app,
    get_db,
    get_current_user,
    now_iso,
    today_vn,
    upload_dir: Path,
    use_postgres: bool,
):
    snaps_dir = upload_dir / "snaps"
    chat_bg_dir = upload_dir / "chat_bg"
    snaps_dir.mkdir(parents=True, exist_ok=True)
    chat_bg_dir.mkdir(parents=True, exist_ok=True)

    init_ext_db(get_db, use_postgres)
    router = APIRouter(prefix="/api/ext", tags=["yokki-ext"])

    # --- 1. PRIVACY & SAFE DIRECTORY ---
    @router.get("/privacy")
    def get_my_privacy(u: dict = Depends(get_current_user)):
        return {
            "is_private": bool(u.get("is_private", 0)),
            "hide_online": bool(u.get("hide_online", 0)),
            "hide_read_receipt": bool(u.get("hide_read_receipt", 0)),
            "birthday": u.get("birthday") or "",
            "show_birthday": bool(u.get("show_birthday", 1)),
            "max_post_chars": MAX_POST_CHARS,
        }

    @router.put("/privacy")
    def update_my_privacy(body: PrivacyBody, u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            updates = []
            vals = []
            if body.is_private is not None:
                updates.append("is_private = ?")
                vals.append(1 if body.is_private else 0)
            if body.hide_online is not None:
                updates.append("hide_online = ?")
                vals.append(1 if body.hide_online else 0)
            if body.hide_read_receipt is not None:
                updates.append("hide_read_receipt = ?")
                vals.append(1 if body.hide_read_receipt else 0)
            if body.birthday is not None:
                bday = body.birthday.strip()[:10]
                updates.append("birthday = ?")
                vals.append(bday)
            if body.show_birthday is not None:
                updates.append("show_birthday = ?")
                vals.append(1 if body.show_birthday else 0)
            if updates:
                vals.append(u["id"])
                conn.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = ?", tuple(vals))
                conn.commit()
            return {"ok": True}
        finally:
            conn.close()

    @router.get("/users/safe")
    def list_users_safe(u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            fids = _friend_ids(conn, u["id"])
            blocked_rows = conn.execute(
                "SELECT blocker_id, blocked_id FROM user_blocks WHERE blocker_id = ? OR blocked_id = ?",
                (u["id"], u["id"]),
            ).fetchall()
            blocked_ids = set()
            for b in blocked_rows:
                blocked_ids.add(b["blocked_id"] if b["blocker_id"] == u["id"] else b["blocker_id"])
            rows = conn.execute(
                """
                SELECT id, username, display_name, role, avatar_url, cover_url, bio,
                       status_text, is_private, hide_online, birthday, show_birthday
                FROM users
                WHERE is_locked = 0
                ORDER BY id ASC
                """
            ).fetchall()
            out = []
            for r in rows:
                uid = r["id"]
                if uid in blocked_ids and uid != u["id"]:
                    continue
                is_me = uid == u["id"]
                is_fr = uid in fids
                priv = bool(r["is_private"])
                hide_on = bool(r["hide_online"])
                item = {
                    "id": uid,
                    "username": r["username"],
                    "display_name": r["display_name"],
                    "role": r["role"],
                    "avatar_url": r["avatar_url"] or "",
                    "is_friend": is_fr,
                    "is_private": priv,
                    "status_text": ((r["status_text"] or "online") if (is_me or (is_fr and not hide_on)) else "offline"),
                }
                if is_me or is_fr or not priv:
                    item["cover_url"] = r["cover_url"] or ""
                    item["bio"] = r["bio"] or ""
                    if r["show_birthday"] and (is_me or is_fr):
                        item["birthday"] = r["birthday"] or ""
                else:
                    item["cover_url"] = ""
                    item["bio"] = ""
                out.append(item)
            return out
        finally:
            conn.close()

    @router.get("/profile/{target_id}/gate")
    def profile_gate(target_id: int, u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            target = conn.execute(
                """
                SELECT id, username, display_name, role, avatar_url, cover_url, bio,
                       status_text, is_private, hide_online, birthday, show_birthday
                FROM users WHERE id = ?
                """,
                (target_id,),
            ).fetchone()
            if not target:
                raise HTTPException(status_code=404, detail="Không tìm thấy người dùng")
            is_me = target_id == u["id"]
            is_fr = False if is_me else _is_friend(conn, u["id"], target_id)
            by_me, by_them = (False, False) if is_me else _is_blocked_either(conn, u["id"], target_id)
            if not is_me and not by_me and not by_them:
                conn.execute(
                    "INSERT OR IGNORE INTO profile_views (profile_user_id, viewer_id, viewed_day, viewed_at) VALUES (?, ?, ?, ?)",
                    (target_id, u["id"], today_vn(), now_iso()),
                )
                conn.commit()
            can_view = (is_me or is_fr or not bool(target["is_private"])) and not by_me and not by_them
            return {
                "can_view_content": can_view,
                "is_friend": is_fr,
                "is_private": bool(target["is_private"]),
                "is_blocked_by_me": by_me,
                "is_blocking_me": by_them,
                "profile": {
                    "id": target["id"],
                    "username": target["username"],
                    "display_name": target["display_name"],
                    "role": target["role"],
                    "avatar_url": target["avatar_url"] or "",
                    "cover_url": (target["cover_url"] or "") if can_view else "",
                    "bio": (target["bio"] or "") if can_view else "",
                    "status_text": ((target["status_text"] or "online") if (is_me or (is_fr and not bool(target["hide_online"]) and not by_me and not by_them)) else "offline"),
                    "birthday": (target["birthday"] or "") if (can_view and (is_me or is_fr) and target["show_birthday"]) else "",
                },
            }
        finally:
            conn.close()

    @router.get("/profile/viewers")
    def my_profile_viewers(limit: int = Query(50, ge=1, le=200), u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            rows = conn.execute(
                """
                SELECT pv.viewer_id, pv.viewed_day, pv.viewed_at,
                       us.username, us.display_name, us.avatar_url
                FROM profile_views pv
                JOIN users us ON us.id = pv.viewer_id
                WHERE pv.profile_user_id = ?
                ORDER BY pv.viewed_at DESC
                LIMIT ?
                """,
                (u["id"], limit),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    # --- 2. POST META & RANKED FEED ---
    @router.patch("/posts/{post_id}/meta")
    def update_post_meta(post_id: int, body: PostMetaBody, u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            post = conn.execute("SELECT id, user_id FROM posts WHERE id = ?", (post_id,)).fetchone()
            if not post:
                raise HTTPException(status_code=404, detail="Không tìm thấy bài đăng")
            if post["user_id"] != u["id"] and u["role"] != "owner":
                raise HTTPException(status_code=403, detail="Không có quyền sửa bài đăng này")
            updates = []
            vals = []
            if body.privacy is not None:
                if body.privacy not in ("public", "friends", "private"):
                    raise HTTPException(status_code=400, detail="Chế độ riêng tư không hợp lệ")
                updates.append("privacy = ?")
                vals.append(body.privacy)
            if body.mood is not None:
                updates.append("mood = ?")
                vals.append(body.mood.strip()[:80])
            if body.checkin is not None:
                updates.append("checkin = ?")
                vals.append(body.checkin.strip()[:120])
            if body.extra_media is not None:
                updates.append("extra_media_json = ?")
                vals.append(json.dumps(body.extra_media[:10]))
            if body.repost_of_id is not None:
                updates.append("repost_of_id = ?")
                vals.append(body.repost_of_id)
            if updates:
                vals.append(post_id)
                conn.execute(f"UPDATE posts SET {', '.join(updates)} WHERE id = ?", tuple(vals))
                conn.commit()
            return {"ok": True}
        finally:
            conn.close()

    @router.get("/feed/ranked-ids")
    def ranked_post_ids(u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            fids = _friend_ids(conn, u["id"])
            blocked_rows = conn.execute(
                "SELECT blocker_id, blocked_id FROM user_blocks WHERE blocker_id = ? OR blocked_id = ?",
                (u["id"], u["id"]),
            ).fetchall()
            blocked_ids = {b["blocked_id"] if b["blocker_id"] == u["id"] else b["blocker_id"] for b in blocked_rows}
            followers_rows = conn.execute(
                "SELECT following_id, COUNT(*) AS c FROM follows GROUP BY following_id"
            ).fetchall()
            follower_map = {r["following_id"]: r["c"] for r in followers_rows}
            priv_rows = conn.execute("SELECT id, is_private, role FROM users").fetchall()
            user_meta = {r["id"]: (bool(r["is_private"]), r["role"]) for r in priv_rows}
            posts = conn.execute(
                "SELECT id, user_id, privacy, mood, checkin, extra_media_json, repost_of_id FROM posts ORDER BY id DESC LIMIT 300"
            ).fetchall()
            scored = []
            for p in posts:
                aid = p["user_id"]
                if aid in blocked_ids:
                    continue
                is_me = aid == u["id"]
                is_fr = aid in fids
                priv_profile, arole = user_meta.get(aid, (False, "user"))
                p_privacy = p["privacy"] or "public"
                if not is_me:
                    if priv_profile and not is_fr:
                        continue
                    if p_privacy == "private":
                        continue
                    if p_privacy == "friends" and not is_fr:
                        continue
                score = p["id"]
                if is_fr:
                    score += 500
                if arole == "owner":
                    score += 300
                score += min(400, follower_map.get(aid, 0) * 10)
                scored.append({
                    "id": p["id"],
                    "score": score,
                    "privacy": p_privacy,
                    "mood": p["mood"] or "",
                    "checkin": p["checkin"] or "",
                    "extra_media_json": p["extra_media_json"] or "[]",
                    "repost_of_id": p["repost_of_id"],
                })
            scored.sort(key=lambda x: x["score"], reverse=True)
            return scored
        finally:
            conn.close()

    # --- 3. BLOCK & REPORT ---
    @router.post("/blocks/{target_id}")
    def block_user(target_id: int, u: dict = Depends(get_current_user)):
        if target_id == u["id"]:
            raise HTTPException(status_code=400, detail="Không thể tự chặn chính mình")
        conn = get_db()
        try:
            conn.execute(
                "INSERT OR IGNORE INTO user_blocks (blocker_id, blocked_id, created_at) VALUES (?, ?, ?)",
                (u["id"], target_id, now_iso()),
            )
            conn.execute(
                "DELETE FROM friendships WHERE (user_id = ? AND friend_id = ?) OR (user_id = ? AND friend_id = ?)",
                (u["id"], target_id, target_id, u["id"]),
            )
            conn.commit()
            return {"ok": True}
        finally:
            conn.close()

    @router.delete("/blocks/{target_id}")
    def unblock_user(target_id: int, u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            conn.execute(
                "DELETE FROM user_blocks WHERE blocker_id = ? AND blocked_id = ?",
                (u["id"], target_id),
            )
            conn.commit()
            return {"ok": True}
        finally:
            conn.close()

    @router.get("/blocks")
    def list_blocks(u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            rows = conn.execute(
                """
                SELECT b.blocked_id AS id, b.created_at, us.username, us.display_name, us.avatar_url
                FROM user_blocks b
                JOIN users us ON us.id = b.blocked_id
                WHERE b.blocker_id = ?
                ORDER BY b.created_at DESC
                """,
                (u["id"],),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @router.post("/reports")
    def create_report(body: ReportBody, u: dict = Depends(get_current_user)):
        reason = body.reason.strip()[:500]
        if len(reason) < 3:
            raise HTTPException(status_code=400, detail="Vui lòng nhập lý do báo cáo")
        conn = get_db()
        try:
            cur = conn.execute(
                """
                INSERT INTO user_reports (reporter_id, target_user_id, target_type, target_id, reason, status, created_at)
                VALUES (?, ?, ?, ?, ?, 'pending', ?)
                """,
                (u["id"], body.target_user_id, body.target_type[:30], body.target_id, reason, now_iso()),
            )
            conn.commit()
            return {"id": cur.lastrowid, "ok": True}
        finally:
            conn.close()

    @router.get("/reports")
    def list_reports(u: dict = Depends(get_current_user)):
        if u["role"] != "owner":
            raise HTTPException(status_code=403, detail="Chỉ Owner mới xem được báo cáo")
        conn = get_db()
        try:
            rows = conn.execute(
                """
                SELECT r.*, rep.username AS reporter_username, tgt.username AS target_username
                FROM user_reports r
                LEFT JOIN users rep ON rep.id = r.reporter_id
                LEFT JOIN users tgt ON tgt.id = r.target_user_id
                ORDER BY r.id DESC
                LIMIT 200
                """
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    # --- 4. NOTES 24H & BIRTHDAYS ---
    @router.post("/notes")
    def create_note(body: NoteBody, u: dict = Depends(get_current_user)):
        content = body.content.strip()[:120]
        if not content:
            raise HTTPException(status_code=400, detail="Nội dung ghi chú không được trống")
        conn = get_db()
        try:
            conn.execute("DELETE FROM user_notes WHERE user_id = ?", (u["id"],))
            cur = conn.execute(
                "INSERT INTO user_notes (user_id, content, mood, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
                (u["id"], content, body.mood.strip()[:20], _vn_now_iso(0), _vn_now_iso(24)),
            )
            conn.commit()
            return {"id": cur.lastrowid, "content": content, "mood": body.mood.strip()[:20]}
        finally:
            conn.close()

    @router.get("/notes")
    def list_notes(u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            fids = _friend_ids(conn, u["id"])
            fids.add(u["id"])
            now_s = _vn_now_iso(0)
            rows = conn.execute(
                """
                SELECT n.id, n.user_id, n.content, n.mood, n.created_at, n.expires_at,
                       us.username, us.display_name, us.avatar_url
                FROM user_notes n
                JOIN users us ON us.id = n.user_id
                WHERE n.expires_at > ?
                ORDER BY n.created_at DESC
                """,
                (now_s,),
            ).fetchall()
            return [dict(r) for r in rows if r["user_id"] in fids]
        finally:
            conn.close()

    @router.delete("/notes/{note_id}")
    def delete_note(note_id: int, u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            conn.execute("DELETE FROM user_notes WHERE id = ? AND user_id = ?", (note_id, u["id"]))
            conn.commit()
            return {"ok": True}
        finally:
            conn.close()

    @router.get("/birthdays/today")
    def birthdays_today(u: dict = Depends(get_current_user)):
        today = today_vn()
        year_str = today[:4]
        mmdd = today[5:]
        conn = get_db()
        try:
            fids = _friend_ids(conn, u["id"])
            if not fids:
                return []
            rows = conn.execute(
                "SELECT id, username, display_name, avatar_url, birthday, show_birthday FROM users WHERE show_birthday = 1 AND birthday != ''"
            ).fetchall()
            found = []
            for r in rows:
                b = (r["birthday"] or "").strip()
                if r["id"] in fids and len(b) >= 5 and b[-5:] == mmdd:
                    found.append(dict(r))
                    exists = conn.execute(
                        "SELECT 1 FROM birthday_notified WHERE user_id = ? AND target_user_id = ? AND year_str = ?",
                        (u["id"], r["id"], year_str),
                    ).fetchone()
                    if not exists:
                        conn.execute(
                            "INSERT OR IGNORE INTO birthday_notified (user_id, target_user_id, year_str) VALUES (?, ?, ?)",
                            (u["id"], r["id"], year_str),
                        )
            conn.commit()
            return found
        finally:
            conn.close()

    # --- 5. INSTANT SNAPS (LOCKET STYLE, SIGNED PRIVATE MEDIA) ---
    _snap_priv_state = {"ready": False}

    def _ensure_snap_privacy_table(conn):
        if _snap_priv_state["ready"]:
            return
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS snap_privacy (
                snap_id INTEGER PRIMARY KEY,
                privacy TEXT NOT NULL DEFAULT 'friends'
            )
            """
        )
        conn.commit()
        _snap_priv_state["ready"] = True

    def _snap_secret_key() -> bytes:
        import hashlib, os
        raw = (
            os.environ.get("YOKKI_SNAP_SECRET")
            or os.environ.get("JWT_SECRET")
            or os.environ.get("DATABASE_URL")
            or "yokki-local-dev-snap-secret"
        )
        return hashlib.sha256((raw + "|yokki-snap-v1").encode("utf-8")).digest()

    def _sign_snap_url(snap_id: int, viewer_id: int, ttl: int = 3600) -> str:
        import hashlib, hmac, time
        exp = int(time.time()) + ttl
        msg = f"{snap_id}:{viewer_id}:{exp}".encode("utf-8")
        sig = hmac.new(_snap_secret_key(), msg, hashlib.sha256).hexdigest()
        return f"/api/ext/snaps/{snap_id}/media?uid={viewer_id}&exp={exp}&sig={sig}"

    def _verify_snap_sig(snap_id: int, viewer_id: int, exp: int, sig: str) -> bool:
        import hashlib, hmac, time
        if not sig or exp < int(time.time()):
            return False
        msg = f"{snap_id}:{viewer_id}:{exp}".encode("utf-8")
        expected = hmac.new(_snap_secret_key(), msg, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, sig)

    @router.post("/snaps")
    async def create_snap(
        file: UploadFile = File(...),
        caption: str = Form(""),
        privacy: str = Form("friends"),
        u: dict = Depends(get_current_user),
    ):
        priv = (privacy or "friends").strip().lower()
        if priv not in ("private", "friends", "public"):
            priv = "friends"
        ext = _safe_ext(file.filename)
        if ext in ALLOWED_IMAGE_EXT:
            media_type = "image"
            max_bytes = MAX_SNAP_IMAGE_BYTES
        elif ext in ALLOWED_VIDEO_EXT:
            media_type = "video"
            max_bytes = MAX_SNAP_VIDEO_BYTES
        else:
            raise HTTPException(status_code=400, detail="Định dạng ảnh/video không được hỗ trợ")
        raw = await file.read()
        if len(raw) > max_bytes:
            raise HTTPException(status_code=413, detail="Dung lượng file vượt giới hạn")
        fname = f"{uuid.uuid4().hex}{ext}"
        dest = snaps_dir / fname
        dest.write_bytes(raw)
        media_url = f"/uploads/snaps/{fname}"
        conn = get_db()
        try:
            _ensure_snap_privacy_table(conn)
            cur = conn.execute(
                "INSERT INTO instant_snaps (user_id, media_url, media_type, caption, created_at, is_deleted) VALUES (?, ?, ?, ?, ?, 0)",
                (u["id"], media_url, media_type, caption.strip()[:200], now_iso()),
            )
            snap_id = cur.lastrowid
            if snap_id:
                conn.execute("DELETE FROM snap_privacy WHERE snap_id = ?", (snap_id,))
                conn.execute("INSERT INTO snap_privacy (snap_id, privacy) VALUES (?, ?)", (snap_id, priv))
            conn.commit()
            return {
                "id": snap_id,
                "user_id": u["id"],
                "media_url": _sign_snap_url(snap_id, u["id"]) if snap_id else media_url,
                "media_type": media_type,
                "caption": caption.strip()[:200],
                "privacy": priv,
            }
        finally:
            conn.close()

    @router.get("/snaps")
    def list_snaps(u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            _ensure_snap_privacy_table(conn)
            uid = u["id"]
            fids = _friend_ids(conn, uid)
            priv_rows = conn.execute("SELECT snap_id, privacy FROM snap_privacy").fetchall()
            priv_map = {r["snap_id"]: r["privacy"] for r in priv_rows}
            rows = conn.execute(
                """
                SELECT s.id, s.user_id, s.media_url, s.media_type, s.caption, s.created_at,
                       us.username, us.display_name, us.avatar_url
                FROM instant_snaps s
                JOIN users us ON us.id = s.user_id
                WHERE s.is_deleted = 0
                ORDER BY s.id DESC
                LIMIT 200
                """
            ).fetchall()
            out = []
            for r in rows:
                owner_id = r["user_id"]
                priv = priv_map.get(r["id"], "friends")
                if owner_id != uid:
                    b_me, b_them = _is_blocked_either(conn, uid, owner_id)
                    if b_me or b_them:
                        continue
                    if priv == "private":
                        continue
                    if priv == "friends" and owner_id not in fids:
                        continue
                item = dict(r)
                item["privacy"] = priv
                item["media_url"] = _sign_snap_url(r["id"], uid)
                out.append(item)
            return out
        finally:
            conn.close()

    @router.get("/snaps/{snap_id}/media")
    def serve_snap_media(snap_id: int, uid: int = 0, exp: int = 0, sig: str = ""):
        from fastapi.responses import FileResponse
        if not uid or not _verify_snap_sig(snap_id, uid, exp, sig):
            raise HTTPException(status_code=403, detail="Liên kết SnapCam không hợp lệ hoặc đã hết hạn")
        conn = get_db()
        try:
            _ensure_snap_privacy_table(conn)
            row = conn.execute(
                "SELECT id, user_id, media_url, is_deleted FROM instant_snaps WHERE id = ?",
                (snap_id,),
            ).fetchone()
            if not row or row["is_deleted"]:
                raise HTTPException(status_code=404, detail="Không tìm thấy khoảnh khắc")
            owner_id = row["user_id"]
            if owner_id != uid:
                b_me, b_them = _is_blocked_either(conn, uid, owner_id)
                if b_me or b_them:
                    raise HTTPException(status_code=403, detail="Không có quyền xem")
                prow = conn.execute("SELECT privacy FROM snap_privacy WHERE snap_id = ?", (snap_id,)).fetchone()
                priv = prow["privacy"] if prow else "friends"
                if priv == "private":
                    raise HTTPException(status_code=403, detail="Ảnh này đang để riêng tư")
                if priv == "friends" and owner_id not in _friend_ids(conn, uid):
                    raise HTTPException(status_code=403, detail="Chỉ bạn bè mới xem được khoảnh khắc này")
            fname = Path(str(row["media_url"])).name
            dest = (snaps_dir / fname).resolve()
            if dest.parent != snaps_dir.resolve() or not dest.is_file():
                raise HTTPException(status_code=404, detail="Tệp không còn tồn tại trên máy chủ")
            return FileResponse(str(dest))
        finally:
            conn.close()

    @router.delete("/snaps/{snap_id}")
    def delete_snap(snap_id: int, u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            row = conn.execute("SELECT user_id, media_url FROM instant_snaps WHERE id = ?", (snap_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Không tìm thấy khoảnh khắc")
            if row["user_id"] != u["id"] and u["role"] != "owner":
                raise HTTPException(status_code=403, detail="Chỉ người đăng mới xóa được")
            conn.execute("UPDATE instant_snaps SET is_deleted = 1 WHERE id = ?", (snap_id,))
            conn.commit()
            return {"ok": True}
        finally:
            conn.close()

    # --- 6. CHAT SETTINGS, THEME, NICKNAME, BG, PIN, MUTE, HIDE ---
    @router.post("/chat/upload-bg")
    async def upload_chat_bg(file: UploadFile = File(...), u: dict = Depends(get_current_user)):
        ext = _safe_ext(file.filename)
        if ext not in ALLOWED_IMAGE_EXT:
            raise HTTPException(status_code=400, detail="Chỉ chấp nhận file ảnh làm nền chat")
        raw = await file.read()
        if len(raw) > MAX_BG_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="Ảnh nền tối đa 10MB")
        fname = f"{uuid.uuid4().hex}{ext}"
        (chat_bg_dir / fname).write_bytes(raw)
        return {"bg_url": f"/uploads/chat_bg/{fname}"}

    @router.get("/chat/settings")
    def list_chat_settings(u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            rows = conn.execute(
                "SELECT * FROM chat_settings WHERE user_id = ?",
                (u["id"],),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @router.get("/chat/settings/{peer_id}")
    def get_chat_setting(peer_id: int, u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            row = conn.execute(
                "SELECT * FROM chat_settings WHERE user_id = ? AND peer_id = ?",
                (u["id"], peer_id),
            ).fetchone()
            if not row:
                return {
                    "peer_id": peer_id,
                    "nickname": "",
                    "custom_title": "",
                    "bg_url": "",
                    "theme": "default",
                    "is_pinned": 0,
                    "is_muted": 0,
                    "hidden_at": "",
                }
            return dict(row)
        finally:
            conn.close()

    @router.put("/chat/settings/{peer_id}")
    def save_chat_setting(peer_id: int, body: ChatSettingBody, u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            existing = conn.execute(
                "SELECT * FROM chat_settings WHERE user_id = ? AND peer_id = ?",
                (u["id"], peer_id),
            ).fetchone()
            now_s = now_iso()
            if not existing:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO chat_settings
                    (user_id, peer_id, nickname, custom_title, bg_url, theme, is_pinned, is_muted, hidden_at, updated_at)
                    VALUES (?, ?, '', '', '', 'default', 0, 0, '', ?)
                    """,
                    (u["id"], peer_id, now_s),
                )
            updates = ["updated_at = ?"]
            vals = [now_s]
            if body.nickname is not None:
                updates.append("nickname = ?")
                vals.append(body.nickname.strip()[:50])
            if body.custom_title is not None:
                updates.append("custom_title = ?")
                vals.append(body.custom_title.strip()[:60])
            if body.bg_url is not None:
                updates.append("bg_url = ?")
                vals.append(body.bg_url.strip()[:300])
            if body.theme is not None:
                if body.theme not in ALLOWED_CHAT_THEMES:
                    raise HTTPException(status_code=400, detail="Khung chat không hợp lệ")
                updates.append("theme = ?")
                vals.append(body.theme)
            if body.is_pinned is not None:
                updates.append("is_pinned = ?")
                vals.append(1 if body.is_pinned else 0)
            if body.is_muted is not None:
                updates.append("is_muted = ?")
                vals.append(1 if body.is_muted else 0)
            if body.hide_chat is not None:
                updates.append("hidden_at = ?")
                vals.append(now_s if body.hide_chat else "")
            vals.extend([u["id"], peer_id])
            conn.execute(
                f"UPDATE chat_settings SET {', '.join(updates)} WHERE user_id = ? AND peer_id = ?",
                tuple(vals),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM chat_settings WHERE user_id = ? AND peer_id = ?",
                (u["id"], peer_id),
            ).fetchone()
            return dict(row)
        finally:
            conn.close()

    # --- 7. GROUP CHATS ---
    @router.post("/groups")
    def create_group(body: GroupCreateBody, u: dict = Depends(get_current_user)):
        name = body.name.strip()[:80]
        if len(name) < 2:
            raise HTTPException(status_code=400, detail="Tên nhóm tối thiểu 2 ký tự")
        conn = get_db()
        try:
            now_s = now_iso()
            cur = conn.execute(
                "INSERT INTO chat_groups (owner_id, name, created_at) VALUES (?, ?, ?)",
                (u["id"], name, now_s),
            )
            gid = cur.lastrowid
            conn.execute(
                "INSERT OR IGNORE INTO chat_group_members (group_id, user_id, role, joined_at) VALUES (?, ?, 'admin', ?)",
                (gid, u["id"], now_s),
            )
            for mid in set(body.member_ids):
                if mid != u["id"]:
                    conn.execute(
                        "INSERT OR IGNORE INTO chat_group_members (group_id, user_id, role, joined_at) VALUES (?, ?, 'member', ?)",
                        (gid, int(mid), now_s),
                    )
            conn.commit()
            return {"id": gid, "name": name}
        finally:
            conn.close()

    @router.get("/groups")
    def list_my_groups(u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            rows = conn.execute(
                """
                SELECT g.*, m.is_pinned, m.is_muted, m.role AS my_role
                FROM chat_groups g
                JOIN chat_group_members m ON m.group_id = g.id
                WHERE m.user_id = ?
                ORDER BY m.is_pinned DESC, g.id DESC
                """,
                (u["id"],),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @router.post("/groups/{group_id}/members")
    def add_group_member(group_id: int, body: GroupMemberBody, u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            me = conn.execute(
                "SELECT role FROM chat_group_members WHERE group_id = ? AND user_id = ?",
                (group_id, u["id"]),
            ).fetchone()
            if not me:
                raise HTTPException(status_code=403, detail="Bạn không thuộc nhóm này")
            conn.execute(
                "INSERT OR IGNORE INTO chat_group_members (group_id, user_id, role, joined_at) VALUES (?, ?, 'member', ?)",
                (group_id, body.user_id, now_iso()),
            )
            conn.commit()
            return {"ok": True}
        finally:
            conn.close()

    @router.get("/groups/{group_id}/messages")
    def get_group_messages(group_id: int, u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            me = conn.execute(
                "SELECT 1 FROM chat_group_members WHERE group_id = ? AND user_id = ?",
                (group_id, u["id"]),
            ).fetchone()
            if not me:
                raise HTTPException(status_code=403, detail="Bạn không thuộc nhóm này")
            rows = conn.execute(
                """
                SELECT gm.*, us.username, us.display_name, us.avatar_url
                FROM chat_group_messages gm
                JOIN users us ON us.id = gm.sender_id
                WHERE gm.group_id = ?
                ORDER BY gm.id ASC
                LIMIT 200
                """,
                (group_id,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @router.post("/groups/{group_id}/messages")
    def send_group_message(group_id: int, body: GroupMsgBody, u: dict = Depends(get_current_user)):
        content = body.content.strip()[:2000]
        if not content and not body.attachment_url:
            raise HTTPException(status_code=400, detail="Tin nhắn trống")
        conn = get_db()
        try:
            me = conn.execute(
                "SELECT 1 FROM chat_group_members WHERE group_id = ? AND user_id = ?",
                (group_id, u["id"]),
            ).fetchone()
            if not me:
                raise HTTPException(status_code=403, detail="Bạn không thuộc nhóm này")
            cur = conn.execute(
                "INSERT INTO chat_group_messages (group_id, sender_id, content, attachment_url, created_at) VALUES (?, ?, ?, ?, ?)",
                (group_id, u["id"], content, body.attachment_url.strip()[:300], now_iso()),
            )
            conn.commit()
            return {"id": cur.lastrowid, "group_id": group_id, "content": content}
        finally:
            conn.close()

    # --- 8. CALL LOGS 1-1 ---
    @router.post("/calls/log")
    def log_call(body: CallLogBody, u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            cur = conn.execute(
                "INSERT INTO call_logs (caller_id, callee_id, call_type, status, started_at) VALUES (?, ?, ?, ?, ?)",
                (u["id"], body.callee_id, body.call_type[:20], body.status[:20], now_iso()),
            )
            conn.commit()
            return {"id": cur.lastrowid}
        finally:
            conn.close()

    @router.get("/calls/history")
    def call_history(u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            rows = conn.execute(
                """
                SELECT * FROM call_logs
                WHERE caller_id = ? OR callee_id = ?
                ORDER BY id DESC
                LIMIT 50
                """,
                (u["id"], u["id"]),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    # --- 9. GROUPED NOTIFICATIONS (STRICTLY FRIEND / FOLLOW / MESSAGE) ---
    @router.get("/notifications/grouped")
    def grouped_notifications(u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            rows = conn.execute(
                """
                SELECT n.id, n.actor_id, n.notif_type, n.title, n.body, n.link_tab,
                       n.target_type, n.target_id, n.is_read, n.created_at,
                       us.username AS actor_username, us.display_name AS actor_name, us.avatar_url AS actor_avatar
                FROM notifications n
                LEFT JOIN users us ON us.id = n.actor_id
                WHERE n.user_id = ?
                ORDER BY n.id DESC
                LIMIT 200
                """,
                (u["id"],),
            ).fetchall()
            follows = []
            friends = []
            messages_map = {}
            for r in rows:
                d = dict(r)
                nt = (d.get("notif_type") or "").lower()
                if "follow" in nt:
                    follows.append(d)
                elif "friend" in nt or "request" in nt:
                    friends.append(d)
                elif "msg" in nt or "message" in nt or "chat" in nt or "dm" in nt:
                    aid = d.get("actor_id") or 0
                    if aid not in messages_map:
                        messages_map[aid] = d
            return {
                "follows": {
                    "count": len(follows),
                    "unread": sum(1 for x in follows if not x["is_read"]),
                    "items": follows,
                },
                "friends": {
                    "count": len(friends),
                    "unread": sum(1 for x in friends if not x["is_read"]),
                    "items": friends,
                },
                "messages": list(messages_map.values()),
                "total_unread": (
                    sum(1 for x in follows if not x["is_read"])
                    + sum(1 for x in friends if not x["is_read"])
                    + sum(1 for x in messages_map.values() if not x["is_read"])
                ),
            }
        finally:
            conn.close()

    # --- 10. STREAK (STARTS AT 5, MILESTONES 5..1000) + STORIES + PETS ---
    @router.get("/streaks/overview")
    def streaks_overview(u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            fids = _friend_ids(conn, u["id"])
            if not fids:
                return {"milestones": STREAK_MILESTONES, "pairs": []}

            ordered_fids = sorted(fids)
            pair_map = {fid: _pair_id(u["id"], fid) for fid in ordered_fids}
            pair_ids = list(pair_map.values())
            placeholders = ",".join("?" for _ in pair_ids)

            streak_rows = conn.execute(
                q(f"SELECT pair_id, count FROM streaks WHERE pair_id IN ({placeholders})"),
                tuple(pair_ids),
            ).fetchall()
            streak_by_pair = {r["pair_id"]: int(r["count"]) for r in streak_rows}

            pet_rows = conn.execute(
                q(f"SELECT * FROM streak_pets WHERE pair_id IN ({placeholders})"),
                tuple(pair_ids),
            ).fetchall()
            pet_by_pair = {r["pair_id"]: dict(r) for r in pet_rows}

            results = []
            for fid in ordered_fids:
                pid = pair_map[fid]
                raw_count = streak_by_pair.get(pid, 0)
                unlocked = _unlocked_milestones(raw_count)
                results.append({
                    "friend_id": fid,
                    "pair_id": pid,
                    "raw_count": raw_count,
                    "is_active": raw_count >= 5,
                    "display_count": raw_count if raw_count >= 5 else 0,
                    "unlocked_milestones": unlocked,
                    "next_milestone": next((m for m in STREAK_MILESTONES if m > raw_count), None),
                    "pet": pet_by_pair.get(pid),
                })
            return {"milestones": STREAK_MILESTONES, "pairs": results}
        finally:
            conn.close()

    @router.get("/streaks/{friend_id}")
    def streak_detail(friend_id: int, u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            if not _is_friend(conn, u["id"], friend_id):
                raise HTTPException(status_code=403, detail="Chỉ tính chuỗi với người đã kết bạn")
            pid = _pair_id(u["id"], friend_id)
            st = conn.execute("SELECT count FROM streaks WHERE pair_id = ?", (pid,)).fetchone()
            raw_count = int(st["count"]) if st else 0
            unlocked = _unlocked_milestones(raw_count)
            pet = conn.execute("SELECT * FROM streak_pets WHERE pair_id = ?", (pid,)).fetchone()
            if not pet and raw_count >= 5:
                conn.execute(
                    "INSERT OR IGNORE INTO streak_pets (pair_id, pet_name, pet_species, level, outfit_code, accessory_code, updated_at) VALUES (?, 'Mochi Lửa', 'cat', ?, '', '', ?)",
                    (pid, _pet_level_from_streak(raw_count), now_iso()),
                )
                conn.commit()
                pet = conn.execute("SELECT * FROM streak_pets WHERE pair_id = ?", (pid,)).fetchone()
            catalog = [dict(r) for r in conn.execute("SELECT * FROM pet_catalog ORDER BY min_streak ASC").fetchall()]
            for c in catalog:
                c["unlocked"] = raw_count >= c["min_streak"]
                if c["unlocked"]:
                    conn.execute(
                        "INSERT OR IGNORE INTO pet_inventory (pair_id, item_code, unlocked_at) VALUES (?, ?, ?)",
                        (pid, c["code"], now_iso()),
                    )
            conn.commit()
            return {
                "pair_id": pid,
                "raw_count": raw_count,
                "is_active": raw_count >= 5,
                "milestones": STREAK_MILESTONES,
                "unlocked_milestones": unlocked,
                "pet": dict(pet) if pet else None,
                "catalog": catalog,
            }
        finally:
            conn.close()

    @router.post("/streaks/{friend_id}/pet")
    def update_streak_pet(friend_id: int, body: PetUpdateBody, u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            if not _is_friend(conn, u["id"], friend_id):
                raise HTTPException(status_code=403, detail="Chỉ tùy chỉnh Pet với người đã kết bạn")
            pid = _pair_id(u["id"], friend_id)
            st = conn.execute("SELECT count FROM streaks WHERE pair_id = ?", (pid,)).fetchone()
            raw_count = int(st["count"]) if st else 0
            if raw_count < 5:
                raise HTTPException(status_code=400, detail="Cần đạt chuỗi 5 ngày để mở khóa Pet chuỗi")
            conn.execute(
                "INSERT OR IGNORE INTO streak_pets (pair_id, pet_name, pet_species, level, outfit_code, accessory_code, updated_at) VALUES (?, 'Mochi Lửa', 'cat', ?, '', '', ?)",
                (pid, _pet_level_from_streak(raw_count), now_iso()),
            )
            updates = ["level = ?", "updated_at = ?"]
            vals = [_pet_level_from_streak(raw_count), now_iso()]
            if body.pet_name is not None:
                updates.append("pet_name = ?")
                vals.append(body.pet_name.strip()[:40] or "Mochi Lửa")
            if body.pet_species is not None and body.pet_species in ("cat", "dog", "fox", "dragon", "bunny"):
                updates.append("pet_species = ?")
                vals.append(body.pet_species)
            for field_name, slot in ((body.outfit_code, "outfit"), (body.accessory_code, "accessory")):
                if field_name is not None:
                    if field_name == "":
                        updates.append(f"{slot}_code = ?")
                        vals.append("")
                    else:
                        item = conn.execute(
                            "SELECT * FROM pet_catalog WHERE code = ? AND slot = ?",
                            (field_name, slot),
                        ).fetchone()
                        if not item or raw_count < item["min_streak"]:
                            raise HTTPException(status_code=400, detail="Phụ kiện/trang phục chưa đủ mốc chuỗi để mở khóa")
                        updates.append(f"{slot}_code = ?")
                        vals.append(field_name)
            vals.append(pid)
            conn.execute(f"UPDATE streak_pets SET {', '.join(updates)} WHERE pair_id = ?", tuple(vals))
            conn.commit()
            pet = conn.execute("SELECT * FROM streak_pets WHERE pair_id = ?", (pid,)).fetchone()
            return dict(pet)
        finally:
            conn.close()

    @router.post("/streaks/{friend_id}/story")
    def post_streak_story(friend_id: int, body: StreakStoryBody, u: dict = Depends(get_current_user)):
        if body.milestone not in STREAK_MILESTONES:
            raise HTTPException(status_code=400, detail="Mốc chuỗi không hợp lệ")
        conn = get_db()
        try:
            if not _is_friend(conn, u["id"], friend_id):
                raise HTTPException(status_code=403, detail="Chỉ đăng Story mốc với bạn bè")
            pid = _pair_id(u["id"], friend_id)
            st = conn.execute("SELECT count FROM streaks WHERE pair_id = ?", (pid,)).fetchone()
            raw_count = int(st["count"]) if st else 0
            if raw_count < body.milestone:
                raise HTTPException(status_code=400, detail=f"Chưa đạt mốc chuỗi {body.milestone} ngày")
            cur = conn.execute(
                """
                INSERT INTO streak_stories (pair_id, milestone, author_id, partner_id, caption, media_url, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (pid, body.milestone, u["id"], friend_id, body.caption.strip()[:300], body.media_url.strip()[:300], now_iso()),
            )
            conn.commit()
            return {"id": cur.lastrowid, "milestone": body.milestone, "pair_id": pid}
        finally:
            conn.close()

    @router.get("/streaks/stories/feed")
    def list_streak_stories(u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            fids = _friend_ids(conn, u["id"])
            fids.add(u["id"])
            rows = conn.execute(
                """
                SELECT ss.*, a.username AS author_username, a.display_name AS author_name, a.avatar_url AS author_avatar,
                       p.username AS partner_username, p.display_name AS partner_name
                FROM streak_stories ss
                JOIN users a ON a.id = ss.author_id
                JOIN users p ON p.id = ss.partner_id
                ORDER BY ss.id DESC
                LIMIT 100
                """
            ).fetchall()
            return [dict(r) for r in rows if r["author_id"] in fids or r["partner_id"] in fids]
        finally:
            conn.close()


    # === EXT_V2_PATCH ===
    posts_dir = upload_dir / "posts"
    posts_dir.mkdir(parents=True, exist_ok=True)

    class ExtPostCreateBody(BaseModel):
        content: str = ""
        tags: str = ""
        media_url: str = ""
        extra_media: list[str] = []
        privacy: str = "public"
        mood: str = ""
        checkin: str = ""

    class ExtGroupSettingsBody(BaseModel):
        name: Optional[str] = None
        theme: Optional[str] = None
        is_pinned: Optional[bool] = None
        is_muted: Optional[bool] = None

    @router.get("/health")
    def ext_health():
        conn = get_db()
        try:
            tables = [
                "users", "posts", "short_videos", "notifications",
                "user_blocks", "user_reports", "profile_views", "user_notes",
                "instant_snaps", "chat_settings", "chat_groups", "streak_pets",
            ]
            counts = {}
            for t in tables:
                try:
                    counts[t] = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                except Exception as ex:
                    counts[t] = f"ERR:{type(ex).__name__}"
            return {"ok": True, "postgres": use_postgres, "counts": counts}
        finally:
            conn.close()

    @router.post("/posts/upload-media")
    async def ext_upload_post_media(file: UploadFile = File(...), u: dict = Depends(get_current_user)):
        ext = _safe_ext(file.filename)
        if ext in ALLOWED_IMAGE_EXT:
            max_b = MAX_SNAP_IMAGE_BYTES
            mtype = "image"
        elif ext in ALLOWED_VIDEO_EXT:
            max_b = MAX_SNAP_VIDEO_BYTES
            mtype = "video"
        else:
            raise HTTPException(status_code=400, detail="Định dạng file không hỗ trợ")
        raw = await file.read()
        if len(raw) > max_b:
            raise HTTPException(status_code=413, detail="Dung lượng file quá lớn")
        fname = f"{uuid.uuid4().hex}{ext}"
        (posts_dir / fname).write_bytes(raw)
        return {"url": f"/uploads/posts/{fname}", "media_type": mtype}

    @router.post("/posts/create")
    def ext_create_post(body: ExtPostCreateBody, u: dict = Depends(get_current_user)):
        content = (body.content or "").strip()
        if len(content) > MAX_POST_CHARS:
            raise HTTPException(status_code=400, detail=f"Bài đăng tối đa {MAX_POST_CHARS} ký tự")
        if not content and not body.media_url and not body.extra_media:
            raise HTTPException(status_code=400, detail="Cần nhập nội dung hoặc đính kèm ảnh/video")
        priv = body.privacy if body.privacy in ("public", "friends", "private") else "public"
        first_media = (body.media_url or "").strip()[:300]
        extras = [x.strip()[:300] for x in (body.extra_media or []) if x and x.strip()][:10]
        if not first_media and extras:
            first_media = extras[0]
            extras = extras[1:]
        conn = get_db()
        try:
            now_s = now_iso()
            cur = conn.execute(
                """
                INSERT INTO posts (user_id, content, tags, media_url, privacy, share_count, updated_at, created_at, mood, checkin, extra_media_json)
                VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
                """,
                (
                    u["id"], content, (body.tags or "").strip()[:200], first_media,
                    priv, now_s, now_s, (body.mood or "").strip()[:80],
                    (body.checkin or "").strip()[:120], json.dumps(extras),
                ),
            )
            conn.commit()
            return {"id": cur.lastrowid, "ok": True, "privacy": priv}
        finally:
            conn.close()

    @router.get("/feed/ranked")
    def ext_ranked_feed(u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            fids = _friend_ids(conn, u["id"])
            blocked_rows = conn.execute(
                "SELECT blocker_id, blocked_id FROM user_blocks WHERE blocker_id = ? OR blocked_id = ?",
                (u["id"], u["id"]),
            ).fetchall()
            blocked_ids = {b["blocked_id"] if b["blocker_id"] == u["id"] else b["blocker_id"] for b in blocked_rows}
            followers_rows = conn.execute(
                "SELECT following_id, COUNT(*) AS c FROM follows GROUP BY following_id"
            ).fetchall()
            follower_map = {r["following_id"]: r["c"] for r in followers_rows}
            rows = conn.execute(
                """
                SELECT p.id, p.user_id, p.content, p.tags, p.media_url, p.privacy, p.share_count,
                       p.created_at, p.mood, p.checkin, p.extra_media_json, p.repost_of_id,
                       us.username, us.display_name, us.avatar_url, us.role, us.is_private
                FROM posts p
                JOIN users us ON us.id = p.user_id
                ORDER BY p.id DESC
                LIMIT 150
                """
            ).fetchall()
            out = []
            for p in rows:
                aid = p["user_id"]
                if aid in blocked_ids:
                    continue
                is_me = aid == u["id"]
                is_fr = aid in fids
                priv_profile = bool(p["is_private"])
                p_priv = p["privacy"] or "public"
                if not is_me:
                    if priv_profile and not is_fr:
                        continue
                    if p_priv == "private":
                        continue
                    if p_priv == "friends" and not is_fr:
                        continue
                score = p["id"] + (500 if is_fr else 0) + (300 if p["role"] == "owner" else 0) + min(400, follower_map.get(aid, 0) * 10)
                d = dict(p)
                d["score"] = score
                try:
                    d["extra_media"] = json.loads(d.get("extra_media_json") or "[]")
                except Exception:
                    d["extra_media"] = []
                out.append(d)
            out.sort(key=lambda x: x["score"], reverse=True)
            return out
        finally:
            conn.close()

    @router.post("/posts/{post_id}/repost")
    def ext_repost(post_id: int, u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            orig = conn.execute(
                """
                SELECT p.*, us.display_name, us.username, us.is_private
                FROM posts p JOIN users us ON us.id = p.user_id
                WHERE p.id = ?
                """,
                (post_id,),
            ).fetchone()
            if not orig:
                raise HTTPException(status_code=404, detail="Không tìm thấy bài gốc")
            if orig["user_id"] != u["id"]:
                if (orig["privacy"] or "public") == "private":
                    raise HTTPException(status_code=403, detail="Bài viết riêng tư không thể đăng lại")
                if (bool(orig["is_private"]) or (orig["privacy"] or "public") == "friends") and not _is_friend(conn, u["id"], orig["user_id"]):
                    raise HTTPException(status_code=403, detail="Chỉ bạn bè mới đăng lại được bài này")
            now_s = now_iso()
            prefix = f"Đăng lại từ @{orig['username']}:\n"
            body_text = (prefix + (orig["content"] or ""))[:MAX_POST_CHARS]
            cur = conn.execute(
                """
                INSERT INTO posts (user_id, content, tags, media_url, privacy, share_count, updated_at, created_at, mood, checkin, extra_media_json, repost_of_id)
                VALUES (?, ?, ?, ?, 'public', 0, ?, ?, ?, ?, ?, ?)
                """,
                (
                    u["id"], body_text, orig["tags"] or "", orig["media_url"] or "",
                    now_s, now_s, orig["mood"] or "", orig["checkin"] or "",
                    orig["extra_media_json"] or "[]", post_id,
                ),
            )
            conn.execute("UPDATE posts SET share_count = COALESCE(share_count, 0) + 1 WHERE id = ?", (post_id,))
            conn.commit()
            return {"id": cur.lastrowid, "repost_of_id": post_id, "ok": True}
        finally:
            conn.close()

    @router.get("/posts/{post_id}")
    def ext_get_single_post(post_id: int, u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            row = conn.execute(
                """
                SELECT p.*, us.username, us.display_name, us.avatar_url, us.is_private
                FROM posts p JOIN users us ON us.id = p.user_id
                WHERE p.id = ?
                """,
                (post_id,),
            ).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Không tìm thấy bài đăng")
            aid = row["user_id"]
            if aid != u["id"]:
                by_me, by_them = _is_blocked_either(conn, u["id"], aid)
                if by_me or by_them:
                    raise HTTPException(status_code=403, detail="Không có quyền xem bài đăng này")
                is_fr = _is_friend(conn, u["id"], aid)
                if bool(row["is_private"]) and not is_fr:
                    raise HTTPException(status_code=403, detail="Trang cá nhân đang khóa")
                if (row["privacy"] or "public") == "private":
                    raise HTTPException(status_code=403, detail="Bài đăng riêng tư")
                if (row["privacy"] or "public") == "friends" and not is_fr:
                    raise HTTPException(status_code=403, detail="Bài đăng chỉ dành cho bạn bè")
            d = dict(row)
            try:
                d["extra_media"] = json.loads(d.get("extra_media_json") or "[]")
            except Exception:
                d["extra_media"] = []
            return d
        finally:
            conn.close()

    @router.get("/shorts/{short_id}")
    def ext_get_single_short(short_id: int, u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            row = conn.execute(
                """
                SELECT s.*, us.username, us.display_name, us.avatar_url
                FROM short_videos s JOIN users us ON us.id = s.user_id
                WHERE s.id = ?
                """,
                (short_id,),
            ).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Không tìm thấy video ngắn")
            return dict(row)
        finally:
            conn.close()

    @router.put("/groups/{group_id}/settings")
    def ext_group_settings(group_id: int, body: ExtGroupSettingsBody, u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            me = conn.execute(
                "SELECT * FROM chat_group_members WHERE group_id = ? AND user_id = ?",
                (group_id, u["id"]),
            ).fetchone()
            if not me:
                raise HTTPException(status_code=403, detail="Bạn không thuộc nhóm này")
            if body.name is not None and len(body.name.strip()) >= 2:
                conn.execute("UPDATE chat_groups SET name = ? WHERE id = ?", (body.name.strip()[:80], group_id))
            if body.theme is not None and body.theme in ALLOWED_CHAT_THEMES:
                conn.execute("UPDATE chat_groups SET theme = ? WHERE id = ?", (body.theme, group_id))
            if body.is_pinned is not None:
                conn.execute(
                    "UPDATE chat_group_members SET is_pinned = ? WHERE group_id = ? AND user_id = ?",
                    (1 if body.is_pinned else 0, group_id, u["id"]),
                )
            if body.is_muted is not None:
                conn.execute(
                    "UPDATE chat_group_members SET is_muted = ? WHERE group_id = ? AND user_id = ?",
                    (1 if body.is_muted else 0, group_id, u["id"]),
                )
            conn.commit()
            return {"ok": True}
        finally:
            conn.close()

    @router.delete("/groups/{group_id}/leave")
    def ext_leave_group(group_id: int, u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            conn.execute(
                "DELETE FROM chat_group_members WHERE group_id = ? AND user_id = ?",
                (group_id, u["id"]),
            )
            conn.commit()
            return {"ok": True}
        finally:
            conn.close()

    @router.post("/calls/{call_id}/end")
    def ext_end_call(call_id: int, status: str = Query("ended"), u: dict = Depends(get_current_user)):
        conn = get_db()
        try:
            conn.execute(
                "UPDATE call_logs SET status = ?, ended_at = ? WHERE id = ? AND (caller_id = ? OR callee_id = ?)",
                (status[:20], now_iso(), call_id, u["id"], u["id"]),
            )
            conn.commit()
            return {"ok": True}
        finally:
            conn.close()

    app.include_router(router)