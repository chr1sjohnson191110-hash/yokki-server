import asyncio
import hashlib
import os
import random
import re
import secrets
import smtplib
import sqlite3
import threading
import time
import traceback
import uuid
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploads"
AVATAR_DIR = UPLOAD_DIR / "avatars"
COVER_DIR = UPLOAD_DIR / "covers"
POST_MEDIA_DIR = UPLOAD_DIR / "posts"
VIDEO_DIR = UPLOAD_DIR / "videos"
CHAT_MEDIA_DIR = UPLOAD_DIR / "chat"
DB_PATH = BASE_DIR / "yokki.db"
WEB_DIST = BASE_DIR / "dist"

for d in (UPLOAD_DIR, AVATAR_DIR, COVER_DIR, POST_MEDIA_DIR, VIDEO_DIR, CHAT_MEDIA_DIR):
    d.mkdir(parents=True, exist_ok=True)

VN_TZ = timezone(timedelta(hours=7))

SMTP_HOST = os.getenv("YOKKI_SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("YOKKI_SMTP_PORT", "587"))
SMTP_USER = os.getenv("YOKKI_SMTP_USER", "")
SMTP_PASS = os.getenv("YOKKI_SMTP_PASS", "")
SMTP_FROM = os.getenv("YOKKI_SMTP_FROM", SMTP_USER or "noreply@kaluxe.website")

ALLOWED_EXTENSIONS = {
    "avatars": {".jpg", ".jpeg", ".png", ".webp", ".gif"},
    "covers": {".jpg", ".jpeg", ".png", ".webp", ".gif"},
    "posts": {".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".webm", ".mov"},
    "videos": {".mp4", ".webm", ".mov", ".m4v", ".ogg"},
    "chat": {".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".webm", ".pdf", ".txt"},
}

MAX_FILE_SIZES = {
    "avatars": 5 * 1024 * 1024,
    "covers": 10 * 1024 * 1024,
    "posts": 25 * 1024 * 1024,
    "videos": 150 * 1024 * 1024,
    "chat": 20 * 1024 * 1024,
}

EMPTY_ROOM_CLEANUP_SECONDS = 900

app = FastAPI(title="YOKKI API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    pgcode = getattr(exc, "pgcode", None)
    code_tag = f"/{pgcode}" if pgcode else ""
    print(
        f"[YOKKI 500] {request.method} {request.url.path} -> {type(exc).__name__}{code_tag}: {exc}",
        flush=True,
    )
    print(traceback.format_exc(), flush=True)
    headers = {}
    origin = request.headers.get("origin")
    if origin:
        headers["Access-Control-Allow-Origin"] = origin
        headers["Access-Control-Allow-Credentials"] = "true"
    return JSONResponse(
        status_code=500,
        content={"detail": f"L\u1ed7i h\u1ec7 th\u1ed1ng n\u1ed9i b\u1ed9 ({type(exc).__name__}{code_tag})."},
        headers=headers,
    )


@app.get("/uploads/snaps/{filename:path}")
def block_public_snaps(filename: str):
    from fastapi.responses import JSONResponse
    return JSONResponse({"detail": "Ảnh/video SnapCam là nội dung riêng tư"}, status_code=403)


app.mount("/uploads", StaticFiles(directory=str(UPLOAD_DIR)), name="uploads")


class RateLimiter:
    def __init__(self):
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, bucket: str, client_key: str, limit: int, window_seconds: int = 60):
        now = time.monotonic()
        key = f"{bucket}:{client_key}"
        dq = self._hits[key]
        while dq and now - dq[0] > window_seconds:
            dq.popleft()
        if len(dq) >= limit:
            raise HTTPException(
                status_code=429,
                detail="Bạn thao tác quá nhanh. Vui lòng chờ một lát rồi thử lại.",
            )
        dq.append(now)


rate_limiter = RateLimiter()


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def now_iso() -> str:
    return datetime.now(VN_TZ).isoformat()


def today_vn() -> str:
    return datetime.now(VN_TZ).strftime("%Y-%m-%d")


DATABASE_URL = os.getenv("DATABASE_URL", "").strip().strip('"').strip("'")
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = "postgresql://" + DATABASE_URL[len("postgres://"):]
USE_POSTGRES = DATABASE_URL.startswith("postgresql://")

if USE_POSTGRES:
    import psycopg2
    import psycopg2.pool
    DB_INTEGRITY_ERRORS = (sqlite3.IntegrityError, psycopg2.IntegrityError)
else:
    DB_INTEGRITY_ERRORS = (sqlite3.IntegrityError,)

print(f"[YOKKI DB] Mode: {'POSTGRES' if USE_POSTGRES else 'SQLITE'}", flush=True)

_PG_POOL = None
_PG_POOL_LOCK = threading.Lock()
_HAS_ID_CACHE: dict[str, bool] = {}
_PG_CONN_LAST_USED: dict[int, float] = {}


def _get_pg_pool():
    global _PG_POOL
    if _PG_POOL is None:
        with _PG_POOL_LOCK:
            if _PG_POOL is None:
                _PG_POOL = psycopg2.pool.ThreadedConnectionPool(
                    minconn=0,
                    maxconn=10,
                    dsn=DATABASE_URL,
                    connect_timeout=15,
                    keepalives=1,
                    keepalives_idle=30,
                    keepalives_interval=10,
                    keepalives_count=5,
                )
    return _PG_POOL


def _extract_insert_table(tsql: str) -> Optional[str]:
    m = re.match(
        r"INSERT\s+INTO\s+([a-zA-Z_][a-zA-Z0-9_\"]*)",
        tsql.lstrip(),
        flags=re.IGNORECASE,
    )
    if not m:
        return None
    return m.group(1).strip('"').lower()


def _translate_sql(sql: str, has_params: bool = False) -> str:
    s = sql.strip()
    if not s or s.upper().startswith("PRAGMA"):
        return ""
    s = re.sub(r"INTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT", "SERIAL PRIMARY KEY", s, flags=re.IGNORECASE)
    s = re.sub(r"DEFAULT\s*\(\s*datetime\(\s*'now'\s*\)\s*\)", "DEFAULT CURRENT_TIMESTAMP", s, flags=re.IGNORECASE)
    s = re.sub(r"datetime\(\s*'now'\s*\)", "CURRENT_TIMESTAMP", s, flags=re.IGNORECASE)
    is_ignore = bool(re.match(r"INSERT\s+OR\s+IGNORE\s+INTO", s, flags=re.IGNORECASE))
    if is_ignore:
        s = re.sub(r"^INSERT\s+OR\s+IGNORE\s+INTO", "INSERT INTO", s, flags=re.IGNORECASE)
        if "ON CONFLICT" not in s.upper():
            s = s.rstrip(";") + " ON CONFLICT DO NOTHING"
    out = []
    in_str = False
    i = 0
    while i < len(s):
        ch = s[i]
        if ch == "'":
            if in_str and i + 1 < len(s) and s[i + 1] == "'":
                out.append("''")
                i += 2
                continue
            in_str = not in_str
            out.append(ch)
        elif ch == "%" and has_params:
            if i + 1 < len(s) and s[i + 1] == "s" and not in_str:
                out.append("%s")
                i += 2
                continue
            out.append("%%")
        elif ch == "?" and not in_str:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


class _PgRow(dict):
    def __init__(self, cursor_desc, values):
        self._values = tuple(values)
        super().__init__((col[0], val) for col, val in zip(cursor_desc, values))

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


class _PgCursorWrapper:
    def __init__(self, cur, lastrowid=None, rowcount=None):
        self._cur = cur
        self.lastrowid = lastrowid
        self.rowcount = rowcount if rowcount is not None else (cur.rowcount if cur else 0)

    def fetchone(self):
        if not self._cur or not self._cur.description:
            return None
        row = self._cur.fetchone()
        return _PgRow(self._cur.description, row) if row is not None else None

    def fetchall(self):
        if not self._cur or not self._cur.description:
            return []
        return [_PgRow(self._cur.description, r) for r in self._cur.fetchall()]

    def __iter__(self):
        return iter(self.fetchall())


class _PgConnWrapper:
    def __init__(self, raw_conn, pool=None):
        self._conn = raw_conn
        self._pool = pool
        self._closed = False

    def _run(self, cur, tsql: str, params):
        sql_clean = tsql.strip()
        try:
            if params:
                cur.execute(sql_clean, tuple(params))
            else:
                cur.execute(sql_clean)
        except Exception as e:
            if getattr(e, "pgcode", None) == "42601":
                print(f"[YOKKI SQL 42601] {sql_clean[:300]} | params={params}")
            raise

    def execute(self, sql: str, params=()):
        has_params = bool(params)
        tsql = _translate_sql(sql, has_params=has_params)
        if not tsql:
            return _PgCursorWrapper(None)
        cur = self._conn.cursor()
        upper = tsql.lstrip().upper()
        is_insert = upper.startswith("INSERT INTO")
        if is_insert and "RETURNING" not in upper and "ON CONFLICT DO NOTHING" not in upper:
            tbl = _extract_insert_table(tsql)
            has_id = _HAS_ID_CACHE.get(tbl) if tbl else None
            if has_id is True:
                self._run(cur, tsql.strip().rstrip(";").strip() + " RETURNING id", params)
                row = cur.fetchone()
                return _PgCursorWrapper(cur, lastrowid=(row[0] if row else None), rowcount=cur.rowcount)
            if has_id is None:
                cur.execute("SAVEPOINT yokki_lastid")
                try:
                    self._run(cur, tsql.strip().rstrip(";").strip() + " RETURNING id", params)
                    row = cur.fetchone()
                    rc = cur.rowcount
                    cur.execute("RELEASE SAVEPOINT yokki_lastid")
                    if tbl:
                        _HAS_ID_CACHE[tbl] = True
                    return _PgCursorWrapper(cur, lastrowid=(row[0] if row else None), rowcount=rc)
                except Exception as e:
                    cur.execute("ROLLBACK TO SAVEPOINT yokki_lastid")
                    cur.execute("RELEASE SAVEPOINT yokki_lastid")
                    if getattr(e, "pgcode", None) != "42703":
                        raise
                    if tbl:
                        _HAS_ID_CACHE[tbl] = False
                    cur = self._conn.cursor()
        self._run(cur, tsql, params)
        return _PgCursorWrapper(cur)

    def executemany(self, sql: str, seq_of_params):
        tsql = _translate_sql(sql, has_params=True)
        if not tsql:
            return _PgCursorWrapper(None)
        rows = [tuple(p) for p in seq_of_params]
        if not rows:
            return _PgCursorWrapper(None)
        cur = self._conn.cursor()
        cur.executemany(tsql, rows)
        return _PgCursorWrapper(cur)

    def executescript(self, script: str):
        for stmt in script.split(";"):
            cleaned = "\n".join(
                ln for ln in stmt.splitlines() if not ln.strip().startswith("--")
            ).strip()
            if cleaned:
                self.execute(cleaned)

    def cursor(self):
        return self._conn.cursor()

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._pool is not None:
            try:
                if self._conn.closed:
                    _PG_CONN_LAST_USED.pop(id(self._conn), None); self._pool.putconn(self._conn, close=True)
                    return
                if self._conn.info.transaction_status != 0:
                    self._conn.rollback()
                _PG_CONN_LAST_USED[id(self._conn)] = time.time()
                self._pool.putconn(self._conn)
            except Exception:
                try:
                    _PG_CONN_LAST_USED.pop(id(self._conn), None); self._pool.putconn(self._conn, close=True)
                except Exception:
                    pass
        else:
            try:
                self._conn.close()
            except Exception:
                pass

    def __del__(self):
        if not getattr(self, "_closed", True):
            self.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type:
            self._conn.rollback()
        else:
            self._conn.commit()


def get_db():
    if USE_POSTGRES:
        pool = _get_pg_pool()
        for _ in range(3):
            try:
                raw = pool.getconn()
            except Exception:
                break
            if raw.closed:
                _PG_CONN_LAST_USED.pop(id(raw), None)
                pool.putconn(raw, close=True)
                continue
            last_used = _PG_CONN_LAST_USED.get(id(raw), 0.0)
            if last_used and (time.time() - last_used > 25):
                try:
                    c = raw.cursor()
                    c.execute("SELECT 1")
                    c.close()
                    raw.rollback()
                except Exception:
                    _PG_CONN_LAST_USED.pop(id(raw), None)
                    try:
                        pool.putconn(raw, close=True)
                    except Exception:
                        pass
                    continue
            return _PgConnWrapper(raw, pool=pool)
        raw = psycopg2.connect(DATABASE_URL, connect_timeout=15)
        return _PgConnWrapper(raw, pool=None)
    conn = sqlite3.connect(str(DB_PATH), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA cache_size=-64000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def _ensure_schema_migrations(conn: sqlite3.Connection):
    migrations = {
        "users": {
            "email": "ALTER TABLE users ADD COLUMN email TEXT",
            "bio": "ALTER TABLE users ADD COLUMN bio TEXT DEFAULT ''",
            "cover_url": "ALTER TABLE users ADD COLUMN cover_url TEXT DEFAULT ''",
            "status_text": "ALTER TABLE users ADD COLUMN status_text TEXT DEFAULT 'online'",
        },
        "posts": {
            "privacy": "ALTER TABLE posts ADD COLUMN privacy TEXT NOT NULL DEFAULT 'public'",
            "share_count": "ALTER TABLE posts ADD COLUMN share_count INTEGER NOT NULL DEFAULT 0",
            "updated_at": "ALTER TABLE posts ADD COLUMN updated_at TEXT DEFAULT ''",
        },
        "short_videos": {
            "tags": "ALTER TABLE short_videos ADD COLUMN tags TEXT DEFAULT ''",
            "share_count": "ALTER TABLE short_videos ADD COLUMN share_count INTEGER NOT NULL DEFAULT 0",
        },
        "video_comments": {
            "parent_id": "ALTER TABLE video_comments ADD COLUMN parent_id INTEGER",
        },
        "messages": {
            "attachment_url": "ALTER TABLE messages ADD COLUMN attachment_url TEXT DEFAULT ''",
            "is_recalled": "ALTER TABLE messages ADD COLUMN is_recalled INTEGER NOT NULL DEFAULT 0",
        },
        "notifications": {
            "target_type": "ALTER TABLE notifications ADD COLUMN target_type TEXT DEFAULT ''",
            "target_id": "ALTER TABLE notifications ADD COLUMN target_id INTEGER",
        },
    }
    for table, additions in migrations.items():
        if USE_POSTGRES:
            cols = [row[0] for row in conn.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = ?", (table,)).fetchall()]
        else:
            cols = [row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]
        for col_name, ddl in additions.items():
            if col_name not in cols:
                conn.execute(ddl)


def init_db():
    conn = get_db()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            email TEXT,
            display_name TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            token TEXT UNIQUE,
            role TEXT NOT NULL DEFAULT 'user',
            avatar_url TEXT DEFAULT '',
            cover_url TEXT DEFAULT '',
            bio TEXT DEFAULT '',
            status_text TEXT DEFAULT 'online',
            is_locked INTEGER DEFAULT 0,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS password_resets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT NOT NULL,
            otp_code TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            used INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS friendships (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            friend_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at TEXT NOT NULL,
            UNIQUE(user_id, friend_id),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (friend_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS follows (
            follower_id INTEGER NOT NULL,
            following_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (follower_id, following_id),
            FOREIGN KEY (follower_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (following_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS servers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            icon_url TEXT DEFAULT '',
            invite_code TEXT UNIQUE NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS server_members (
            server_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            role TEXT NOT NULL DEFAULT 'member',
            joined_at TEXT NOT NULL,
            PRIMARY KEY (server_id, user_id),
            FOREIGN KEY (server_id) REFERENCES servers(id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS channels (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            server_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            ch_type TEXT NOT NULL DEFAULT 'text',
            position INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY (server_id) REFERENCES servers(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS channel_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            channel_id INTEGER NOT NULL,
            sender_id INTEGER NOT NULL,
            content TEXT NOT NULL,
            attachment_url TEXT DEFAULT '',
            reply_to_id INTEGER,
            created_at TEXT NOT NULL,
            FOREIGN KEY (channel_id) REFERENCES channels(id) ON DELETE CASCADE,
            FOREIGN KEY (sender_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender_id INTEGER NOT NULL,
            receiver_id INTEGER NOT NULL,
            content TEXT NOT NULL,
            attachment_url TEXT DEFAULT '',
            is_read INTEGER DEFAULT 0,
            is_recalled INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY (sender_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (receiver_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS message_reactions (
            message_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            emoji TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (message_id, user_id, emoji),
            FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS direct_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender_id INTEGER NOT NULL,
            receiver_id INTEGER NOT NULL,
            content TEXT NOT NULL,
            attachment_url TEXT DEFAULT '',
            is_read INTEGER DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY (sender_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (receiver_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS streaks (
            pair_id TEXT PRIMARY KEY,
            count INTEGER NOT NULL DEFAULT 0,
            last_active_date TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS voice_rooms (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id INTEGER UNIQUE NOT NULL,
            name TEXT NOT NULL,
            is_private INTEGER DEFAULT 1,
            created_at TEXT NOT NULL,
            FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS voice_invites (
            room_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            PRIMARY KEY (room_id, user_id),
            FOREIGN KEY (room_id) REFERENCES voice_rooms(id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            content TEXT NOT NULL,
            tags TEXT DEFAULT '',
            media_url TEXT DEFAULT '',
            privacy TEXT NOT NULL DEFAULT 'public',
            share_count INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS likes (
            user_id INTEGER NOT NULL,
            post_id INTEGER NOT NULL,
            PRIMARY KEY (user_id, post_id),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS post_likes (
            user_id INTEGER NOT NULL,
            post_id INTEGER NOT NULL,
            reaction TEXT NOT NULL DEFAULT 'like',
            created_at TEXT NOT NULL,
            PRIMARY KEY (user_id, post_id),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS post_comments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            post_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            parent_id INTEGER,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS post_comment_likes (
            user_id INTEGER NOT NULL,
            comment_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (user_id, comment_id),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (comment_id) REFERENCES post_comments(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS short_videos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            video_url TEXT NOT NULL,
            thumbnail_url TEXT DEFAULT '',
            caption TEXT DEFAULT '',
            tags TEXT DEFAULT '',
            views INTEGER NOT NULL DEFAULT 0,
            share_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS video_likes (
            user_id INTEGER NOT NULL,
            video_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (user_id, video_id),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (video_id) REFERENCES short_videos(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS video_comments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            video_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            parent_id INTEGER,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (video_id) REFERENCES short_videos(id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS video_comment_likes (
            user_id INTEGER NOT NULL,
            comment_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (user_id, comment_id),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (comment_id) REFERENCES video_comments(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS bookmarks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            item_type TEXT NOT NULL,
            item_id INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(user_id, item_type, item_id),
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            actor_id INTEGER,
            notif_type TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            link_tab TEXT DEFAULT 'feed',
            target_type TEXT DEFAULT '',
            target_id INTEGER,
            is_read INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS system_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_users_email ON users(email);
        CREATE INDEX IF NOT EXISTS idx_friendships_user ON friendships(user_id, status);
        CREATE INDEX IF NOT EXISTS idx_friendships_friend ON friendships(friend_id, status);
        CREATE INDEX IF NOT EXISTS idx_follows_follower ON follows(follower_id);
        CREATE INDEX IF NOT EXISTS idx_follows_following ON follows(following_id);
        CREATE INDEX IF NOT EXISTS idx_channels_server ON channels(server_id, position);
        CREATE INDEX IF NOT EXISTS idx_channel_msgs_ch ON channel_messages(channel_id, id);
        CREATE INDEX IF NOT EXISTS idx_msgs_pair ON messages(sender_id, receiver_id, id);
        CREATE INDEX IF NOT EXISTS idx_msg_reactions_msg ON message_reactions(message_id);
        CREATE INDEX IF NOT EXISTS idx_dm_pair ON direct_messages(sender_id, receiver_id, id);
        CREATE INDEX IF NOT EXISTS idx_posts_user_id ON posts(user_id, id);
        CREATE INDEX IF NOT EXISTS idx_post_comments_post ON post_comments(post_id, id);
        CREATE INDEX IF NOT EXISTS idx_post_comment_likes_c ON post_comment_likes(comment_id);
        CREATE INDEX IF NOT EXISTS idx_videos_id ON short_videos(id);
        CREATE INDEX IF NOT EXISTS idx_video_comments_video ON video_comments(video_id, id);
        CREATE INDEX IF NOT EXISTS idx_video_comment_likes_c ON video_comment_likes(comment_id);
        CREATE INDEX IF NOT EXISTS idx_bookmarks_user ON bookmarks(user_id, item_type, item_id);
        CREATE INDEX IF NOT EXISTS idx_notifs_user ON notifications(user_id, is_read, id);
    """)

    _ensure_schema_migrations(conn)

    defaults = {
        "limit_one_voice_room": "1",
        "voice_private_default": "1",
        "allow_stranger_friend": "1",
        "require_invite_code": "0",
    }
    for k, v in defaults.items():
        conn.execute("INSERT OR IGNORE INTO system_settings (key, value) VALUES (?, ?)", (k, v))

    conn.commit()
    conn.close()


init_db()


def pair_key(a: int, b: int) -> str:
    return f"{min(a, b)}_{max(a, b)}"


def update_streak(conn: sqlite3.Connection, a: int, b: int) -> int:
    pk = pair_key(a, b)
    today = today_vn()
    yesterday = (datetime.now(VN_TZ) - timedelta(days=1)).strftime("%Y-%m-%d")
    row = conn.execute("SELECT count, last_active_date FROM streaks WHERE pair_id = ?", (pk,)).fetchone()
    if not row:
        conn.execute("INSERT INTO streaks (pair_id, count, last_active_date) VALUES (?, 1, ?)", (pk, today))
        return 1
    count, last_date = row["count"], row["last_active_date"]
    if last_date == today:
        return count
    new_count = count + 1 if last_date == yesterday else 1
    conn.execute("UPDATE streaks SET count = ?, last_active_date = ? WHERE pair_id = ?", (new_count, today, pk))
    return new_count


def get_streak(conn: sqlite3.Connection, a: int, b: int) -> dict:
    pk = pair_key(a, b)
    row = conn.execute("SELECT count, last_active_date FROM streaks WHERE pair_id = ?", (pk,)).fetchone()
    if not row:
        return {"count": 0, "kept_today": False}
    return {"count": row["count"], "kept_today": row["last_active_date"] == today_vn()}


def get_friendship_status(conn: sqlite3.Connection, me_id: int, other_id: int) -> str:
    if me_id == other_id:
        return "self"
    row = conn.execute(
        """
        SELECT user_id, friend_id, status FROM friendships
        WHERE (user_id = ? AND friend_id = ?) OR (user_id = ? AND friend_id = ?)
        LIMIT 1
        """,
        (me_id, other_id, other_id, me_id),
    ).fetchone()
    if not row:
        return "none"
    if row["status"] == "accepted":
        return "accepted"
    return "pending_sent" if row["user_id"] == me_id else "pending_received"


def are_friends(conn: sqlite3.Connection, a: int, b: int) -> bool:
    return get_friendship_status(conn, a, b) == "accepted"


def hash_password(password: str, salt: Optional[str] = None) -> str:
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000)
    return f"{salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    if "$" not in stored:
        return False
    salt, _ = stored.split("$", 1)
    return secrets.compare_digest(hash_password(password, salt), stored)


def get_current_user(authorization: Optional[str] = Header(default=None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Chưa đăng nhập")
    token = authorization.replace("Bearer ", "", 1).strip()
    if not token:
        raise HTTPException(status_code=401, detail="Chưa đăng nhập")
    conn = get_db()
    user = conn.execute("SELECT * FROM users WHERE token = ?", (token,)).fetchone()
    conn.close()
    if not user:
        raise HTTPException(status_code=401, detail="Phiên đăng nhập hết hạn")
    if user["is_locked"]:
        raise HTTPException(status_code=403, detail="Tài khoản đã bị khóa")
    return dict(user)


def get_optional_user(authorization: Optional[str]) -> Optional[dict]:
    if not authorization or not authorization.startswith("Bearer "):
        return None
    try:
        return get_current_user(authorization)
    except HTTPException:
        return None


def _send_otp_email(to_email: str, otp_code: str):
    if not SMTP_USER or not SMTP_PASS:
        raise HTTPException(
            status_code=500,
            detail="Chưa cấu hình YOKKI_SMTP_USER và YOKKI_SMTP_PASS trên server",
        )
    msg = EmailMessage()
    msg["Subject"] = "YOKKI - Mã OTP khôi phục mật khẩu"
    msg["From"] = SMTP_FROM
    msg["To"] = to_email
    msg.set_content(
        f"Mã OTP khôi phục mật khẩu YOKKI của bạn là: {otp_code}\n"
        f"Mã có hiệu lực trong 10 phút. Không chia sẻ mã này cho người khác."
    )
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=15) as server:
        server.starttls()
        server.login(SMTP_USER, SMTP_PASS)
        server.send_message(msg)


def _get_category_dir(category: str) -> Path:
    mapping = {
        "avatars": AVATAR_DIR,
        "covers": COVER_DIR,
        "posts": POST_MEDIA_DIR,
        "videos": VIDEO_DIR,
        "chat": CHAT_MEDIA_DIR,
    }
    if category not in mapping:
        raise HTTPException(status_code=400, detail="Thư mục tải lên không hợp lệ")
    return mapping[category]


def _remove_local_media(url: str):
    if not url:
        return
    parts = url.strip("/").split("/")
    try:
        if len(parts) == 3 and parts[0] == "uploads":
            cat, fname = parts[1], parts[2]
        elif len(parts) == 5 and parts[:3] == ["api", "media", "stream"]:
            cat, fname = parts[3], parts[4]
        else:
            return
        if cat not in ALLOWED_EXTENSIONS:
            return
        target_dir = _get_category_dir(cat).resolve()
        fpath = (target_dir / Path(fname).name).resolve()
        if fpath.is_file() and fpath.parent == target_dir:
            fpath.unlink(missing_ok=True)
    except Exception:
        pass


clients: dict[int, set[WebSocket]] = {}
voice_state: dict[int, dict[int, dict]] = {}
empty_room_tasks: dict[int, asyncio.Task] = {}


async def ws_send_safe(user_id: int, payload: dict):
    sockets = list(clients.get(user_id, ()))
    if not sockets:
        return
    for ws in sockets:
        try:
            await ws.send_json(payload)
        except Exception:
            group = clients.get(user_id)
            if group:
                group.discard(ws)
                if not group:
                    clients.pop(user_id, None)


async def push_notification(
    user_id: int,
    actor: Optional[dict],
    notif_type: str,
    title: str,
    body: str,
    link_tab: str = "feed",
    target_type: str = "",
    target_id: Optional[int] = None,
):
    if actor and user_id == actor["id"]:
        return
    created = now_iso()
    conn = get_db()
    cur = conn.execute(
        """
        INSERT INTO notifications (user_id, actor_id, notif_type, title, body, link_tab, target_type, target_id, is_read, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
        """,
        (user_id, actor["id"] if actor else None, notif_type, title, body, link_tab, target_type, target_id, created),
    )
    notif_id = cur.lastrowid
    unread_count = conn.execute(
        "SELECT COUNT(*) FROM notifications WHERE user_id = ? AND is_read = 0",
        (user_id,),
    ).fetchone()[0]
    conn.commit()
    conn.close()

    await ws_send_safe(
        user_id,
        {
            "type": "notification",
            "unread_count": unread_count,
            "notification": {
                "id": notif_id,
                "user_id": user_id,
                "actor_id": actor["id"] if actor else None,
                "actor_name": actor["display_name"] if actor else "YOKKI",
                "actor_username": actor["username"] if actor else "",
                "actor_avatar": (actor.get("avatar_url") or "") if actor else "",
                "notif_type": notif_type,
                "title": title,
                "body": body,
                "link_tab": link_tab,
                "target_type": target_type,
                "target_id": target_id,
                "is_read": 0,
                "created_at": created,
            },
        },
    )


async def broadcast_presence(user_id: int, online: bool):
    payload = {"type": "presence", "user_id": user_id, "online": online}
    for uid in list(clients.keys()):
        if uid != user_id:
            await ws_send_safe(uid, payload)


class AuthBody(BaseModel):
    username: str
    password: str
    display_name: Optional[str] = None
    email: Optional[str] = None


class ForgotPasswordRequest(BaseModel):
    email: str


class ResetPasswordRequest(BaseModel):
    email: str
    otp: str
    new_password: str


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class PostUpdateBody(BaseModel):
    content: Optional[str] = None
    tags: Optional[str] = None
    privacy: Optional[str] = None


class CommentBody(BaseModel):
    content: str
    parent_id: Optional[int] = None


class ReactionBody(BaseModel):
    emoji: str


class NotificationReadBody(BaseModel):
    notification_id: Optional[int] = None


class ProfileUpdateBody(BaseModel):
    display_name: Optional[str] = None
    bio: Optional[str] = None
    status_text: Optional[str] = None
    avatar_url: Optional[str] = None
    cover_url: Optional[str] = None


class VoiceRoomBody(BaseModel):
    name: str
    is_private: Optional[bool] = True


class InviteBody(BaseModel):
    username: str


class SettingBody(BaseModel):
    key: str
    value: str


class RoleBody(BaseModel):
    role: str


@app.get("/api/health")
def health():
    return {"status": "ok", "app": "YOKKI"}


@app.post("/api/auth/register")
def register(body: AuthBody, request: Request):
    rate_limiter.check("register", client_ip(request), limit=20, window_seconds=60)
    username = body.username.strip().lower().replace(" ", "")
    email_norm = body.email.strip().lower() if body.email and body.email.strip() else None
    if len(username) < 3 or len(body.password) < 4:
        raise HTTPException(status_code=400, detail="Username tối thiểu 3 ký tự, mật khẩu tối thiểu 4 ký tự")
    conn = get_db()
    count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    role = "owner" if count == 0 else "user"
    token = secrets.token_hex(32)
    created = now_iso()
    try:
        cur = conn.execute(
            """
            INSERT INTO users (username, email, display_name, password_hash, token, role, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                username,
                email_norm,
                (body.display_name or username).strip()[:60],
                hash_password(body.password),
                token,
                role,
                created,
            ),
        )
        new_user_id = cur.lastrowid
        first_srv = conn.execute("SELECT id FROM servers ORDER BY id ASC LIMIT 1").fetchone()
        if not first_srv:
            srv_cur = conn.execute(
                "INSERT INTO servers (owner_id, name, icon_url, invite_code, created_at) VALUES (?, ?, ?, ?, ?)",
                (new_user_id, "YOKKI Lounge", "", "YOKKI2026", created),
            )
            default_server_id = srv_cur.lastrowid
            conn.execute(
                "INSERT OR IGNORE INTO server_members (server_id, user_id, role, joined_at) VALUES (?, ?, 'owner', ?)",
                (default_server_id, new_user_id, created),
            )
            conn.executemany(
                "INSERT INTO channels (server_id, name, ch_type, position, created_at) VALUES (?, ?, ?, ?, ?)",
                [
                    (default_server_id, "chat-chung", "text", 1, created),
                    (default_server_id, "giai-tri", "text", 2, created),
                    (default_server_id, "Phòng Voice", "voice", 3, created),
                ],
            )
        else:
            conn.execute(
                "INSERT OR IGNORE INTO server_members (server_id, user_id, role, joined_at) VALUES (?, ?, 'member', ?)",
                (first_srv["id"], new_user_id, created),
            )
        conn.commit()
    except DB_INTEGRITY_ERRORS:
        conn.close()
        raise HTTPException(status_code=409, detail="Username đã tồn tại")
    user = conn.execute(
        "SELECT id, username, email, display_name, role, avatar_url, cover_url, bio, status_text, created_at FROM users WHERE id = ?",
        (new_user_id,),
    ).fetchone()
    conn.close()
    return {"token": token, "user": dict(user), "is_first_user": count == 0}


@app.post("/api/auth/login")
def login(body: AuthBody, request: Request):
    rate_limiter.check("login", client_ip(request), limit=20, window_seconds=60)
    username = body.username.strip().lower()
    conn = get_db()
    user = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if not user or not verify_password(body.password, user["password_hash"]):
        conn.close()
        raise HTTPException(status_code=401, detail="Sai tài khoản hoặc mật khẩu")
    if user["is_locked"]:
        conn.close()
        raise HTTPException(status_code=403, detail="Tài khoản đã bị khóa")
    token = secrets.token_hex(32)
    conn.execute("UPDATE users SET token = ? WHERE id = ?", (token, user["id"]))
    conn.commit()
    conn.close()
    return {
        "token": token,
        "user": {
            "id": user["id"],
            "username": user["username"],
            "email": user["email"],
            "display_name": user["display_name"],
            "role": user["role"],
            "avatar_url": user["avatar_url"] or "",
            "cover_url": user["cover_url"] or "",
            "bio": user["bio"] or "",
            "status_text": user["status_text"] or "online",
            "created_at": user["created_at"],
        },
    }


@app.post("/api/auth/logout")
def logout(u: dict = Depends(get_current_user)):
    conn = get_db()
    conn.execute("UPDATE users SET token = NULL WHERE id = ?", (u["id"],))
    conn.commit()
    conn.close()
    clients.pop(u["id"], None)
    return {"ok": True}


@app.get("/api/auth/me")
def me(u: dict = Depends(get_current_user)):
    return {
        "id": u["id"],
        "username": u["username"],
        "email": u["email"],
        "display_name": u["display_name"],
        "role": u["role"],
        "avatar_url": u["avatar_url"] or "",
        "cover_url": u.get("cover_url") or "",
        "bio": u.get("bio") or "",
        "status_text": u.get("status_text") or "online",
        "created_at": u["created_at"],
    }


@app.post("/api/auth/forgot-password")
def forgot_password(body: ForgotPasswordRequest, request: Request):
    rate_limiter.check("forgot", client_ip(request), limit=6, window_seconds=60)
    email_norm = body.email.strip().lower()
    conn = get_db()
    user = conn.execute("SELECT id, email FROM users WHERE LOWER(email) = ?", (email_norm,)).fetchone()
    if not user:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy tài khoản với email này")
    otp = f"{random.randint(100000, 999999)}"
    exp = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat()
    conn.execute(
        "INSERT INTO password_resets (email, otp_code, expires_at, used) VALUES (?, ?, ?, 0)",
        (email_norm, otp, exp),
    )
    conn.commit()
    conn.close()
    _send_otp_email(email_norm, otp)
    return {"message": "Đã gửi mã OTP 6 số tới email của bạn"}


@app.post("/api/auth/reset-password")
def reset_password(body: ResetPasswordRequest, request: Request):
    rate_limiter.check("reset", client_ip(request), limit=10, window_seconds=60)
    email_norm = body.email.strip().lower()
    if len(body.new_password) < 4:
        raise HTTPException(status_code=400, detail="Mật khẩu mới tối thiểu 4 ký tự")
    conn = get_db()
    row = conn.execute(
        """
        SELECT id, expires_at, used FROM password_resets
        WHERE LOWER(email) = ? AND otp_code = ?
        ORDER BY id DESC LIMIT 1
        """,
        (email_norm, body.otp.strip()),
    ).fetchone()
    if not row or row["used"]:
        conn.close()
        raise HTTPException(status_code=400, detail="Mã OTP không hợp lệ hoặc đã sử dụng")
    if datetime.fromisoformat(row["expires_at"]) < datetime.now(timezone.utc):
        conn.close()
        raise HTTPException(status_code=400, detail="Mã OTP đã hết hạn (10 phút)")
    conn.execute("UPDATE users SET password_hash = ? WHERE LOWER(email) = ?", (hash_password(body.new_password), email_norm))
    conn.execute("UPDATE password_resets SET used = 1 WHERE id = ?", (row["id"],))
    conn.commit()
    conn.close()
    return {"message": "Đặt lại mật khẩu thành công"}


@app.post("/api/auth/change-password")
def change_password(
    body: ChangePasswordRequest,
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    rate_limiter.check("change_pwd", f"{client_ip(request)}:{current_user['id']}", limit=10, window_seconds=60)
    if len(body.new_password) < 4:
        raise HTTPException(status_code=400, detail="Mật khẩu mới tối thiểu 4 ký tự")
    if not verify_password(body.current_password, current_user["password_hash"]):
        raise HTTPException(status_code=400, detail="Mật khẩu hiện tại không đúng")
    conn = get_db()
    conn.execute(
        "UPDATE users SET password_hash = ? WHERE id = ?",
        (hash_password(body.new_password), current_user["id"]),
    )
    conn.commit()
    conn.close()
    return {"message": "Đổi mật khẩu thành công"}


@app.post("/api/upload/{category}")
async def upload_media(
    category: str,
    file: UploadFile = File(...),
    u: dict = Depends(get_current_user),
):
    target_dir = _get_category_dir(category)
    ext = Path(file.filename or "").suffix.lower()
    if ext not in ALLOWED_EXTENSIONS[category]:
        raise HTTPException(status_code=400, detail=f"Định dạng {ext or '(không rõ)'} không được hỗ trợ cho {category}")

    max_bytes = MAX_FILE_SIZES[category]
    filename = f"{uuid.uuid4().hex}{ext}"
    dest = target_dir / filename
    total_written = 0

    try:
        with dest.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total_written += len(chunk)
                if total_written > max_bytes:
                    raise HTTPException(status_code=413, detail="Tệp vượt quá giới hạn dung lượng cho phép")
                out.write(chunk)
        if total_written == 0:
            raise HTTPException(status_code=400, detail="Tệp tải lên bị rỗng")
    except HTTPException:
        if dest.exists():
            dest.unlink(missing_ok=True)
        raise

    return {
        "url": f"/uploads/{category}/{filename}",
        "stream_url": f"/api/media/stream/{category}/{filename}",
        "size": total_written,
        "filename": file.filename or filename,
    }


@app.get("/api/media/stream/{category}/{filename}")
def stream_media(category: str, filename: str, request: Request):
    target_dir = _get_category_dir(category)
    safe_name = Path(filename).name
    file_path = (target_dir / safe_name).resolve()
    if not file_path.is_file() or file_path.parent != target_dir.resolve():
        raise HTTPException(status_code=404, detail="Không tìm thấy tệp")

    ext = file_path.suffix.lower()
    mime_map = {
        ".mp4": "video/mp4",
        ".webm": "video/webm",
        ".mov": "video/quicktime",
        ".m4v": "video/mp4",
        ".ogg": "video/ogg",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".pdf": "application/pdf",
        ".txt": "text/plain; charset=utf-8",
    }
    media_type = mime_map.get(ext, "application/octet-stream")
    file_size = file_path.stat().st_size
    range_header = request.headers.get("range")

    if not range_header:
        return FileResponse(
            path=str(file_path),
            media_type=media_type,
            headers={
                "Accept-Ranges": "bytes",
                "Cache-Control": "public, max-age=86400",
            },
        )

    try:
        units, range_spec = range_header.split("=", 1)
        if units.strip().lower() != "bytes":
            raise ValueError()
        start_str, end_str = range_spec.split("-", 1)
        start = int(start_str) if start_str.strip() else 0
        end = int(end_str) if end_str.strip() else min(start + 4 * 1024 * 1024 - 1, file_size - 1)
        start = max(0, min(start, file_size - 1))
        end = max(start, min(end, file_size - 1))
    except Exception:
        raise HTTPException(status_code=416, detail="Range không hợp lệ")

    chunk_size = (end - start) + 1

    def iter_file_range():
        with file_path.open("rb") as f:
            f.seek(start)
            remaining = chunk_size
            while remaining > 0:
                data = f.read(min(131072, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data

    headers = {
        "Content-Range": f"bytes {start}-{end}/{file_size}",
        "Accept-Ranges": "bytes",
        "Content-Length": str(chunk_size),
        "Cache-Control": "public, max-age=86400",
    }
    return StreamingResponse(iter_file_range(), status_code=206, media_type=media_type, headers=headers)


# Posts API
def _post_select_sql() -> str:
    return """
        SELECT p.id, p.content, p.tags, p.media_url, p.privacy, p.share_count,
               p.updated_at, p.created_at,
               u.id AS author_id, u.username, u.display_name, u.avatar_url, u.role,
               (SELECT COUNT(*) FROM likes l WHERE l.post_id = p.id) AS like_count,
               (SELECT COUNT(*) FROM post_comments pc WHERE pc.post_id = p.id) AS comment_count,
               EXISTS(SELECT 1 FROM likes l WHERE l.post_id = p.id AND l.user_id = ?) AS is_liked,
               EXISTS(SELECT 1 FROM bookmarks b WHERE b.item_type = 'post' AND b.item_id = p.id AND b.user_id = ?) AS is_bookmarked
        FROM posts p
        JOIN users u ON u.id = p.user_id
    """


@app.get("/api/posts")
def list_posts(
    filter: str = Query(default="all"),
    tag: str = Query(default=""),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    authorization: Optional[str] = Header(default=None),
):
    me_user = get_optional_user(authorization)
    uid = me_user["id"] if me_user else -1
    conn = get_db()

    clauses = ["(p.privacy = 'public' OR p.user_id = ? OR (p.privacy = 'friends' AND EXISTS (SELECT 1 FROM friendships f WHERE f.status = 'accepted' AND ((f.user_id = p.user_id AND f.friend_id = ?) OR (f.friend_id = p.user_id AND f.user_id = ?)))))"]
    params: list = [uid, uid, uid, uid, uid]

    if filter == "mine" and me_user:
        clauses.append("p.user_id = ?")
        params.append(uid)
    elif filter == "media":
        clauses.append("p.media_url != ''")
    elif filter == "friends" and me_user:
        clauses.append(
            "(p.user_id = ? OR EXISTS (SELECT 1 FROM friendships f WHERE f.status = 'accepted' AND ((f.user_id = p.user_id AND f.friend_id = ?) OR (f.friend_id = p.user_id AND f.user_id = ?))))"
        )
        params.extend([uid, uid, uid])
    elif filter == "saved" and me_user:
        clauses.append("EXISTS (SELECT 1 FROM bookmarks b WHERE b.item_type = 'post' AND b.item_id = p.id AND b.user_id = ?)")
        params.append(uid)

    if tag.strip():
        clean_tag = tag.strip().lower().lstrip("#")
        clauses.append("LOWER(p.tags) LIKE ?")
        params.append(f"%{clean_tag}%")

    sql = f"{_post_select_sql()} WHERE {' AND '.join(clauses)} ORDER BY p.id DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


@app.get("/api/posts/{post_id}")
def get_post(post_id: int, authorization: Optional[str] = Header(default=None)):
    me_user = get_optional_user(authorization)
    uid = me_user["id"] if me_user else -1
    conn = get_db()
    row = conn.execute(f"{_post_select_sql()} WHERE p.id = ?", (uid, uid, post_id)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy bài viết")
    if row["privacy"] == "private" and row["author_id"] != uid:
        conn.close()
        raise HTTPException(status_code=403, detail="Bài viết đang ở chế độ riêng tư")
    if row["privacy"] == "friends" and row["author_id"] != uid and not are_friends(conn, uid, row["author_id"]):
        conn.close()
        raise HTTPException(status_code=403, detail="Bài viết chỉ dành cho bạn bè")
    conn.close()
    return dict(row)


@app.post("/api/posts")
async def create_post(
    content: str = Form(...),
    tags: str = Form(""),
    privacy: str = Form("public"),
    file: Optional[UploadFile] = File(default=None),
    u: dict = Depends(get_current_user),
):
    safe_privacy = privacy if privacy in ("public", "friends", "private") else "public"
    media_url = ""
    if file and file.filename:
        ext = Path(file.filename).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS["posts"]:
            raise HTTPException(status_code=400, detail=f"Định dạng {ext or '(không rõ)'} không được hỗ trợ")
        filename = f"{uuid.uuid4().hex}{ext}"
        dest = POST_MEDIA_DIR / filename
        max_bytes = MAX_FILE_SIZES["posts"]
        total_written = 0
        try:
            with dest.open("wb") as out:
                while True:
                    chunk = await file.read(1024 * 1024)
                    if not chunk:
                        break
                    total_written += len(chunk)
                    if total_written > max_bytes:
                        raise HTTPException(status_code=413, detail="Tệp bài viết vượt quá 25 MB")
                    out.write(chunk)
        except HTTPException:
            if dest.exists():
                dest.unlink(missing_ok=True)
            raise
        media_url = f"/uploads/posts/{filename}"
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO posts (user_id, content, tags, media_url, privacy, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (u["id"], content.strip(), tags.strip(), media_url, safe_privacy, now_iso()),
    )
    conn.commit()
    post_id = cur.lastrowid
    conn.close()
    return {"id": post_id, "media_url": media_url, "privacy": safe_privacy}


@app.put("/api/posts/{post_id}")
def update_post(post_id: int, body: PostUpdateBody, u: dict = Depends(get_current_user)):
    conn = get_db()
    post = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
    if not post:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy bài viết")
    if post["user_id"] != u["id"] and u["role"] != "owner":
        conn.close()
        raise HTTPException(status_code=403, detail="Bạn không có quyền chỉnh sửa bài viết này")
    content = body.content.strip() if body.content is not None else post["content"]
    tags = body.tags.strip() if body.tags is not None else post["tags"]
    privacy = body.privacy if body.privacy in ("public", "friends", "private") else post["privacy"]
    updated = now_iso()
    conn.execute(
        "UPDATE posts SET content = ?, tags = ?, privacy = ?, updated_at = ? WHERE id = ?",
        (content, tags, privacy, updated, post_id),
    )
    conn.commit()
    conn.close()
    return {"id": post_id, "content": content, "tags": tags, "privacy": privacy, "updated_at": updated}


@app.delete("/api/posts/{post_id}")
def delete_post(post_id: int, u: dict = Depends(get_current_user)):
    conn = get_db()
    post = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
    if not post:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy bài viết")
    if post["user_id"] != u["id"] and u["role"] != "owner":
        conn.close()
        raise HTTPException(status_code=403, detail="Bạn không có quyền xóa bài viết này")
    conn.execute("DELETE FROM bookmarks WHERE item_type = 'post' AND item_id = ?", (post_id,))
    conn.execute("DELETE FROM posts WHERE id = ?", (post_id,))
    conn.commit()
    conn.close()
    _remove_local_media(post["media_url"])
    return {"ok": True}


@app.post("/api/posts/{post_id}/like")
async def toggle_like(post_id: int, u: dict = Depends(get_current_user)):
    conn = get_db()
    post = conn.execute("SELECT id, user_id, content FROM posts WHERE id = ?", (post_id,)).fetchone()
    if not post:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy bài viết")
    exists = conn.execute(
        "SELECT 1 FROM likes WHERE user_id = ? AND post_id = ?", (u["id"], post_id)
    ).fetchone()
    if exists:
        conn.execute("DELETE FROM likes WHERE user_id = ? AND post_id = ?", (u["id"], post_id))
        liked = False
    else:
        conn.execute("INSERT OR IGNORE INTO likes (user_id, post_id) VALUES (?, ?)", (u["id"], post_id))
        liked = True
    conn.commit()
    count = conn.execute("SELECT COUNT(*) FROM likes WHERE post_id = ?", (post_id,)).fetchone()[0]
    conn.close()
    if liked and post["user_id"] != u["id"]:
        snippet = (post["content"] or "bài viết của bạn").strip()[:45]
        await push_notification(
            post["user_id"],
            u,
            "post_like",
            "Lượt thích mới",
            f"{u['display_name']} đã thích \"{snippet}\"",
            link_tab="feed",
            target_type="post",
            target_id=post_id,
        )
    return {"liked": liked, "like_count": count}


@app.post("/api/posts/{post_id}/share")
def share_post(post_id: int):
    conn = get_db()
    row = conn.execute("SELECT share_count FROM posts WHERE id = ?", (post_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy bài viết")
    conn.execute("UPDATE posts SET share_count = share_count + 1 WHERE id = ?", (post_id,))
    conn.commit()
    count = conn.execute("SELECT share_count FROM posts WHERE id = ?", (post_id,)).fetchone()[0]
    conn.close()
    return {"share_count": count}


@app.post("/api/posts/{post_id}/bookmark")
def toggle_post_bookmark(post_id: int, u: dict = Depends(get_current_user)):
    conn = get_db()
    if not conn.execute("SELECT 1 FROM posts WHERE id = ?", (post_id,)).fetchone():
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy bài viết")
    exists = conn.execute(
        "SELECT 1 FROM bookmarks WHERE user_id = ? AND item_type = 'post' AND item_id = ?",
        (u["id"], post_id),
    ).fetchone()
    if exists:
        conn.execute(
            "DELETE FROM bookmarks WHERE user_id = ? AND item_type = 'post' AND item_id = ?",
            (u["id"], post_id),
        )
        bookmarked = False
    else:
        conn.execute(
            "INSERT OR IGNORE INTO bookmarks (user_id, item_type, item_id, created_at) VALUES (?, 'post', ?, ?)",
            (u["id"], post_id, now_iso()),
        )
        bookmarked = True
    conn.commit()
    conn.close()
    return {"bookmarked": bookmarked}


def _build_comment_tree(rows: list[sqlite3.Row]) -> list[dict]:
    items = [dict(r) for r in rows]
    by_id: dict[int, dict] = {}
    for item in items:
        item["replies"] = []
        by_id[item["id"]] = item
    roots: list[dict] = []
    for item in items:
        pid = item.get("parent_id")
        if pid and pid in by_id:
            by_id[pid]["replies"].append(item)
        else:
            roots.append(item)
    return roots


@app.get("/api/posts/{post_id}/comments")
def list_post_comments(
    post_id: int,
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    authorization: Optional[str] = Header(default=None),
):
    me_user = get_optional_user(authorization)
    uid = me_user["id"] if me_user else -1
    conn = get_db()
    post = conn.execute("SELECT id, user_id, privacy FROM posts WHERE id = ?", (post_id,)).fetchone()
    if not post:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy bài viết")
    if post["privacy"] == "private" and post["user_id"] != uid:
        conn.close()
        raise HTTPException(status_code=403, detail="Bài viết đang ở chế độ riêng tư")
    if post["privacy"] == "friends" and post["user_id"] != uid and not are_friends(conn, uid, post["user_id"]):
        conn.close()
        raise HTTPException(status_code=403, detail="Bài viết chỉ dành cho bạn bè")
    rows = conn.execute(
        """
        SELECT c.id, c.post_id, c.user_id, c.parent_id, c.content, c.created_at,
               u.username, u.display_name, u.avatar_url, u.role,
               (SELECT COUNT(*) FROM post_comment_likes cl WHERE cl.comment_id = c.id) AS like_count,
               EXISTS(SELECT 1 FROM post_comment_likes cl WHERE cl.comment_id = c.id AND cl.user_id = ?) AS is_liked
        FROM post_comments c
        JOIN users u ON u.id = c.user_id
        WHERE c.post_id = ?
        ORDER BY c.id ASC
        LIMIT ? OFFSET ?
        """,
        (uid, post_id, limit, offset),
    ).fetchall()
    total = conn.execute("SELECT COUNT(*) FROM post_comments WHERE post_id = ?", (post_id,)).fetchone()[0]
    conn.close()
    return {"comments": _build_comment_tree(rows), "total": total}


@app.post("/api/posts/{post_id}/comments")
async def create_post_comment(post_id: int, body: CommentBody, u: dict = Depends(get_current_user)):
    text = body.content.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Nội dung bình luận không được để trống")
    conn = get_db()
    post = conn.execute("SELECT id, user_id, privacy FROM posts WHERE id = ?", (post_id,)).fetchone()
    if not post:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy bài viết")
    if post["privacy"] == "private" and post["user_id"] != u["id"]:
        conn.close()
        raise HTTPException(status_code=403, detail="Không thể bình luận bài viết riêng tư")
    if post["privacy"] == "friends" and post["user_id"] != u["id"] and not are_friends(conn, u["id"], post["user_id"]):
        conn.close()
        raise HTTPException(status_code=403, detail="Chỉ bạn bè mới bình luận được bài viết này")
    parent_owner = None
    if body.parent_id:
        parent = conn.execute(
            "SELECT id, user_id FROM post_comments WHERE id = ? AND post_id = ?",
            (body.parent_id, post_id),
        ).fetchone()
        if not parent:
            conn.close()
            raise HTTPException(status_code=404, detail="Không tìm thấy bình luận gốc")
        parent_owner = parent["user_id"]
    created = now_iso()
    cur = conn.execute(
        "INSERT INTO post_comments (post_id, user_id, parent_id, content, created_at) VALUES (?, ?, ?, ?, ?)",
        (post_id, u["id"], body.parent_id, text[:800], created),
    )
    cid = cur.lastrowid
    total = conn.execute("SELECT COUNT(*) FROM post_comments WHERE post_id = ?", (post_id,)).fetchone()[0]
    conn.commit()
    conn.close()

    if post["user_id"] != u["id"]:
        await push_notification(
            post["user_id"],
            u,
            "post_comment",
            "Bình luận mới",
            f"{u['display_name']} đã bình luận: \"{text[:50]}\"",
            link_tab="feed",
            target_type="post",
            target_id=post_id,
        )
    if parent_owner and parent_owner not in (u["id"], post["user_id"]):
        await push_notification(
            parent_owner,
            u,
            "comment_reply",
            "Phản hồi bình luận",
            f"{u['display_name']} đã trả lời bình luận của bạn",
            link_tab="feed",
            target_type="post",
            target_id=post_id,
        )

    return {
        "comment": {
            "id": cid,
            "post_id": post_id,
            "user_id": u["id"],
            "parent_id": body.parent_id,
            "content": text[:800],
            "created_at": created,
            "username": u["username"],
            "display_name": u["display_name"],
            "avatar_url": u["avatar_url"] or "",
            "role": u["role"],
            "like_count": 0,
            "is_liked": 0,
            "replies": [],
        },
        "comment_count": total,
    }


@app.post("/api/posts/comments/{comment_id}/like")
def toggle_post_comment_like(comment_id: int, u: dict = Depends(get_current_user)):
    conn = get_db()
    if not conn.execute("SELECT 1 FROM post_comments WHERE id = ?", (comment_id,)).fetchone():
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy bình luận")
    exists = conn.execute(
        "SELECT 1 FROM post_comment_likes WHERE user_id = ? AND comment_id = ?",
        (u["id"], comment_id),
    ).fetchone()
    if exists:
        conn.execute("DELETE FROM post_comment_likes WHERE user_id = ? AND comment_id = ?", (u["id"], comment_id))
        liked = False
    else:
        conn.execute(
            "INSERT OR IGNORE INTO post_comment_likes (user_id, comment_id, created_at) VALUES (?, ?, ?)",
            (u["id"], comment_id, now_iso()),
        )
        liked = True
    conn.commit()
    count = conn.execute("SELECT COUNT(*) FROM post_comment_likes WHERE comment_id = ?", (comment_id,)).fetchone()[0]
    conn.close()
    return {"liked": liked, "like_count": count}


@app.delete("/api/posts/comments/{comment_id}")
def delete_post_comment(comment_id: int, u: dict = Depends(get_current_user)):
    conn = get_db()
    comment = conn.execute(
        """
        SELECT c.id, c.post_id, c.user_id, p.user_id AS post_owner_id
        FROM post_comments c JOIN posts p ON p.id = c.post_id
        WHERE c.id = ?
        """,
        (comment_id,),
    ).fetchone()
    if not comment:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy bình luận")
    if u["id"] not in (comment["user_id"], comment["post_owner_id"]) and u["role"] != "owner":
        conn.close()
        raise HTTPException(status_code=403, detail="Bạn không có quyền xóa bình luận này")
    conn.execute(
        """
        WITH RECURSIVE tree(id) AS (
            SELECT id FROM post_comments WHERE id = ?
            UNION ALL
            SELECT c.id FROM post_comments c JOIN tree t ON c.parent_id = t.id
        )
        DELETE FROM post_comments WHERE id IN (SELECT id FROM tree)
        """,
        (comment_id,),
    )
    total = conn.execute("SELECT COUNT(*) FROM post_comments WHERE post_id = ?", (comment["post_id"],)).fetchone()[0]
    conn.commit()
    conn.close()
    return {"ok": True, "comment_count": total}


@app.get("/api/hashtags/trending")
def trending_hashtags():
    conn = get_db()
    counts: dict[str, int] = defaultdict(int)
    for table in ("posts", "short_videos"):
        for (raw,) in conn.execute(f"SELECT tags FROM {table} WHERE tags IS NOT NULL AND tags != ''").fetchall():
            for token in raw.replace(",", " ").split():
                clean = token.strip().lower().lstrip("#")
                if len(clean) >= 2:
                    counts[f"#{clean}"] += 1
    conn.close()
    ranked = sorted(counts.items(), key=lambda x: (-x[1], x[0]))[:10]
    return [{"tag": t, "count": c} for t, c in ranked]


# Shorts API
def _short_select_sql() -> str:
    return """
        SELECT s.id, s.caption, s.tags, s.video_url, s.views, s.share_count, s.created_at,
               u.id AS author_id, u.username, u.display_name, u.avatar_url, u.role,
               (SELECT COUNT(*) FROM video_likes vl WHERE vl.video_id = s.id) AS like_count,
               (SELECT COUNT(*) FROM video_comments vc WHERE vc.video_id = s.id) AS comment_count,
               EXISTS(SELECT 1 FROM video_likes vl WHERE vl.video_id = s.id AND vl.user_id = ?) AS is_liked,
               EXISTS(SELECT 1 FROM bookmarks b WHERE b.item_type = 'video' AND b.item_id = s.id AND b.user_id = ?) AS is_bookmarked
        FROM short_videos s
        JOIN users u ON u.id = s.user_id
    """


@app.get("/api/shorts")
def list_shorts(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    authorization: Optional[str] = Header(default=None),
):
    me_user = get_optional_user(authorization)
    uid = me_user["id"] if me_user else -1
    conn = get_db()
    rows = conn.execute(
        f"{_short_select_sql()} ORDER BY s.id DESC LIMIT ? OFFSET ?",
        (uid, uid, limit, offset),
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


@app.get("/api/shorts/{video_id}")
def get_short(video_id: int, authorization: Optional[str] = Header(default=None)):
    me_user = get_optional_user(authorization)
    uid = me_user["id"] if me_user else -1
    conn = get_db()
    row = conn.execute(f"{_short_select_sql()} WHERE s.id = ?", (uid, uid, video_id)).fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Không tìm thấy video")
    return dict(row)


@app.post("/api/shorts")
async def create_short(
    caption: str = Form(""),
    tags: str = Form(""),
    file: UploadFile = File(...),
    u: dict = Depends(get_current_user),
):
    ext = Path(file.filename or "video.mp4").suffix.lower() or ".mp4"
    if ext not in ALLOWED_EXTENSIONS["videos"]:
        raise HTTPException(status_code=400, detail="Chỉ hỗ trợ file video MP4, WebM, MOV, M4V hoặc OGG")
    VIDEO_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid.uuid4().hex}{ext}"
    dest = VIDEO_DIR / filename
    max_bytes = MAX_FILE_SIZES["videos"]
    total_written = 0
    try:
        with dest.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total_written += len(chunk)
                if total_written > max_bytes:
                    raise HTTPException(status_code=413, detail="Video vượt quá giới hạn 150 MB")
                out.write(chunk)
        if total_written == 0:
            raise HTTPException(status_code=400, detail="Tệp video rỗng")
    except HTTPException:
        if dest.exists():
            dest.unlink(missing_ok=True)
        raise
    video_url = f"/api/media/stream/videos/{filename}"
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO short_videos (user_id, caption, tags, video_url, created_at) VALUES (?, ?, ?, ?, ?)",
        (u["id"], caption.strip(), tags.strip(), video_url, now_iso()),
    )
    conn.commit()
    sid = cur.lastrowid
    conn.close()
    return {"id": sid, "video_url": video_url, "size": total_written}


@app.delete("/api/shorts/{video_id}")
def delete_short(video_id: int, u: dict = Depends(get_current_user)):
    conn = get_db()
    video = conn.execute("SELECT * FROM short_videos WHERE id = ?", (video_id,)).fetchone()
    if not video:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy video")
    if video["user_id"] != u["id"] and u["role"] != "owner":
        conn.close()
        raise HTTPException(status_code=403, detail="Bạn không có quyền xóa video này")
    conn.execute("DELETE FROM bookmarks WHERE item_type = 'video' AND item_id = ?", (video_id,))
    conn.execute("DELETE FROM short_videos WHERE id = ?", (video_id,))
    conn.commit()
    conn.close()
    _remove_local_media(video["video_url"])
    return {"ok": True}


@app.post("/api/shorts/{video_id}/view")
def increment_short_view(video_id: int):
    conn = get_db()
    conn.execute("UPDATE short_videos SET views = views + 1 WHERE id = ?", (video_id,))
    conn.commit()
    row = conn.execute("SELECT views FROM short_videos WHERE id = ?", (video_id,)).fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Không tìm thấy video")
    return {"views": row["views"]}


@app.post("/api/shorts/{video_id}/like")
async def toggle_short_like(video_id: int, u: dict = Depends(get_current_user)):
    conn = get_db()
    video = conn.execute("SELECT id, user_id, caption FROM short_videos WHERE id = ?", (video_id,)).fetchone()
    if not video:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy video")
    exists = conn.execute(
        "SELECT 1 FROM video_likes WHERE user_id = ? AND video_id = ?", (u["id"], video_id)
    ).fetchone()
    if exists:
        conn.execute("DELETE FROM video_likes WHERE user_id = ? AND video_id = ?", (u["id"], video_id))
        liked = False
    else:
        conn.execute(
            "INSERT OR IGNORE INTO video_likes (user_id, video_id, created_at) VALUES (?, ?, ?)",
            (u["id"], video_id, now_iso()),
        )
        liked = True
    conn.commit()
    count = conn.execute("SELECT COUNT(*) FROM video_likes WHERE video_id = ?", (video_id,)).fetchone()[0]
    conn.close()
    if liked and video["user_id"] != u["id"]:
        await push_notification(
            video["user_id"],
            u,
            "video_like",
            "Lượt thích video",
            f"{u['display_name']} đã thích video của bạn",
            link_tab="video",
            target_type="video",
            target_id=video_id,
        )
    return {"liked": liked, "like_count": count}


@app.post("/api/shorts/{video_id}/share")
def share_short(video_id: int):
    conn = get_db()
    row = conn.execute("SELECT share_count FROM short_videos WHERE id = ?", (video_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy video")
    conn.execute("UPDATE short_videos SET share_count = share_count + 1 WHERE id = ?", (video_id,))
    conn.commit()
    count = conn.execute("SELECT share_count FROM short_videos WHERE id = ?", (video_id,)).fetchone()[0]
    conn.close()
    return {"share_count": count}


@app.post("/api/shorts/{video_id}/bookmark")
def toggle_short_bookmark(video_id: int, u: dict = Depends(get_current_user)):
    conn = get_db()
    if not conn.execute("SELECT 1 FROM short_videos WHERE id = ?", (video_id,)).fetchone():
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy video")
    exists = conn.execute(
        "SELECT 1 FROM bookmarks WHERE user_id = ? AND item_type = 'video' AND item_id = ?",
        (u["id"], video_id),
    ).fetchone()
    if exists:
        conn.execute(
            "DELETE FROM bookmarks WHERE user_id = ? AND item_type = 'video' AND item_id = ?",
            (u["id"], video_id),
        )
        bookmarked = False
    else:
        conn.execute(
            "INSERT OR IGNORE INTO bookmarks (user_id, item_type, item_id, created_at) VALUES (?, 'video', ?, ?)",
            (u["id"], video_id, now_iso()),
        )
        bookmarked = True
    conn.commit()
    conn.close()
    return {"bookmarked": bookmarked}


@app.get("/api/shorts/{video_id}/comments")
def list_short_comments(
    video_id: int,
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    authorization: Optional[str] = Header(default=None),
):
    me_user = get_optional_user(authorization)
    uid = me_user["id"] if me_user else -1
    conn = get_db()
    rows = conn.execute(
        """
        SELECT c.id, c.video_id, c.user_id, c.parent_id, c.content, c.created_at,
               u.username, u.display_name, u.avatar_url, u.role,
               (SELECT COUNT(*) FROM video_comment_likes cl WHERE cl.comment_id = c.id) AS like_count,
               EXISTS(SELECT 1 FROM video_comment_likes cl WHERE cl.comment_id = c.id AND cl.user_id = ?) AS is_liked
        FROM video_comments c
        JOIN users u ON u.id = c.user_id
        WHERE c.video_id = ?
        ORDER BY c.id ASC
        LIMIT ? OFFSET ?
        """,
        (uid, video_id, limit, offset),
    ).fetchall()
    total = conn.execute("SELECT COUNT(*) FROM video_comments WHERE video_id = ?", (video_id,)).fetchone()[0]
    conn.close()
    return {"comments": _build_comment_tree(rows), "total": total}


@app.post("/api/shorts/{video_id}/comments")
async def create_short_comment(video_id: int, body: CommentBody, u: dict = Depends(get_current_user)):
    text = body.content.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Nội dung bình luận không được để trống")
    conn = get_db()
    video = conn.execute("SELECT id, user_id FROM short_videos WHERE id = ?", (video_id,)).fetchone()
    if not video:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy video")
    parent_owner = None
    if body.parent_id:
        parent = conn.execute(
            "SELECT id, user_id FROM video_comments WHERE id = ? AND video_id = ?",
            (body.parent_id, video_id),
        ).fetchone()
        if not parent:
            conn.close()
            raise HTTPException(status_code=404, detail="Không tìm thấy bình luận gốc")
        parent_owner = parent["user_id"]
    created = now_iso()
    cur = conn.execute(
        "INSERT INTO video_comments (video_id, user_id, parent_id, content, created_at) VALUES (?, ?, ?, ?, ?)",
        (video_id, u["id"], body.parent_id, text[:800], created),
    )
    cid = cur.lastrowid
    total = conn.execute("SELECT COUNT(*) FROM video_comments WHERE video_id = ?", (video_id,)).fetchone()[0]
    conn.commit()
    conn.close()
    if video["user_id"] != u["id"]:
        await push_notification(
            video["user_id"],
            u,
            "video_comment",
            "Bình luận video",
            f"{u['display_name']} đã bình luận: \"{text[:50]}\"",
            link_tab="video",
            target_type="video",
            target_id=video_id,
        )
    if parent_owner and parent_owner not in (u["id"], video["user_id"]):
        await push_notification(
            parent_owner,
            u,
            "comment_reply",
            "Phản hồi bình luận video",
            f"{u['display_name']} đã trả lời bình luận của bạn",
            link_tab="video",
            target_type="video",
            target_id=video_id,
        )
    return {
        "comment": {
            "id": cid,
            "video_id": video_id,
            "user_id": u["id"],
            "parent_id": body.parent_id,
            "content": text[:800],
            "created_at": created,
            "username": u["username"],
            "display_name": u["display_name"],
            "avatar_url": u["avatar_url"] or "",
            "role": u["role"],
            "like_count": 0,
            "is_liked": 0,
            "replies": [],
        },
        "comment_count": total,
    }


@app.post("/api/shorts/comments/{comment_id}/like")
def toggle_short_comment_like(comment_id: int, u: dict = Depends(get_current_user)):
    conn = get_db()
    if not conn.execute("SELECT 1 FROM video_comments WHERE id = ?", (comment_id,)).fetchone():
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy bình luận")
    exists = conn.execute(
        "SELECT 1 FROM video_comment_likes WHERE user_id = ? AND comment_id = ?",
        (u["id"], comment_id),
    ).fetchone()
    if exists:
        conn.execute("DELETE FROM video_comment_likes WHERE user_id = ? AND comment_id = ?", (u["id"], comment_id))
        liked = False
    else:
        conn.execute(
            "INSERT OR IGNORE INTO video_comment_likes (user_id, comment_id, created_at) VALUES (?, ?, ?)",
            (u["id"], comment_id, now_iso()),
        )
        liked = True
    conn.commit()
    count = conn.execute("SELECT COUNT(*) FROM video_comment_likes WHERE comment_id = ?", (comment_id,)).fetchone()[0]
    conn.close()
    return {"liked": liked, "like_count": count}


@app.delete("/api/shorts/comments/{comment_id}")
def delete_short_comment(comment_id: int, u: dict = Depends(get_current_user)):
    conn = get_db()
    comment = conn.execute(
        """
        SELECT c.id, c.video_id, c.user_id, v.user_id AS video_owner_id
        FROM video_comments c JOIN short_videos v ON v.id = c.video_id
        WHERE c.id = ?
        """,
        (comment_id,),
    ).fetchone()
    if not comment:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy bình luận")
    if u["id"] not in (comment["user_id"], comment["video_owner_id"]) and u["role"] != "owner":
        conn.close()
        raise HTTPException(status_code=403, detail="Bạn không có quyền xóa bình luận này")
    conn.execute(
        """
        WITH RECURSIVE tree(id) AS (
            SELECT id FROM video_comments WHERE id = ?
            UNION ALL
            SELECT c.id FROM video_comments c JOIN tree t ON c.parent_id = t.id
        )
        DELETE FROM video_comments WHERE id IN (SELECT id FROM tree)
        """,
        (comment_id,),
    )
    total = conn.execute("SELECT COUNT(*) FROM video_comments WHERE video_id = ?", (comment["video_id"],)).fetchone()[0]
    conn.commit()
    conn.close()
    return {"ok": True, "comment_count": total}


# Bookmarks & Global Search
@app.get("/api/bookmarks")
def get_my_bookmarks(u: dict = Depends(get_current_user)):
    conn = get_db()
    posts = conn.execute(
        f"""
        {_post_select_sql()}
        JOIN bookmarks bk ON bk.item_type = 'post' AND bk.item_id = p.id AND bk.user_id = ?
        ORDER BY bk.id DESC
        """,
        (u["id"], u["id"], u["id"]),
    ).fetchall()
    shorts = conn.execute(
        f"""
        {_short_select_sql()}
        JOIN bookmarks bk ON bk.item_type = 'video' AND bk.item_id = s.id AND bk.user_id = ?
        ORDER BY bk.id DESC
        """,
        (u["id"], u["id"], u["id"]),
    ).fetchall()
    conn.close()
    return {"posts": [dict(r) for r in posts], "shorts": [dict(r) for r in shorts]}


@app.get("/api/search")
def global_search(
    q: str = Query(default=""),
    authorization: Optional[str] = Header(default=None),
):
    term = q.strip().lower()
    if not term:
        return {"users": [], "posts": [], "shorts": [], "rooms": []}
    me_user = get_optional_user(authorization)
    uid = me_user["id"] if me_user else -1
    like_term = f"%{term}%"
    conn = get_db()

    users_rows = conn.execute(
        """
        SELECT id, username, display_name, role, avatar_url, status_text
        FROM users
        WHERE id != ? AND (LOWER(username) LIKE ? OR LOWER(display_name) LIKE ?)
        LIMIT 8
        """,
        (uid, like_term, like_term),
    ).fetchall()
    users = []
    for r in users_rows:
        item = dict(r)
        item["online"] = r["id"] in clients
        users.append(item)

    posts_rows = conn.execute(
        f"""
        {_post_select_sql()}
        WHERE (p.privacy = 'public' OR p.user_id = ?)
          AND (LOWER(p.content) LIKE ? OR LOWER(p.tags) LIKE ?)
        ORDER BY p.id DESC LIMIT 8
        """,
        (uid, uid, uid, like_term, like_term),
    ).fetchall()

    shorts_rows = conn.execute(
        f"""
        {_short_select_sql()}
        WHERE LOWER(s.caption) LIKE ? OR LOWER(s.tags) LIKE ?
        ORDER BY s.id DESC LIMIT 8
        """,
        (uid, uid, like_term, like_term),
    ).fetchall()

    room_rows = conn.execute(
        """
        SELECT v.id, v.owner_id, v.name, v.is_private, u.display_name AS owner_name, u.username AS owner_username
        FROM voice_rooms v JOIN users u ON u.id = v.owner_id
        WHERE LOWER(v.name) LIKE ? OR LOWER(u.display_name) LIKE ?
        LIMIT 6
        """,
        (like_term, like_term),
    ).fetchall()
    rooms = []
    for r in room_rows:
        item = dict(r)
        item["member_count"] = len(voice_state.get(r["id"], {}))
        item["can_join"] = bool(me_user and user_can_join_room(conn, r, me_user))
        rooms.append(item)

    conn.close()
    return {
        "users": users,
        "posts": [dict(r) for r in posts_rows],
        "shorts": [dict(r) for r in shorts_rows],
        "rooms": rooms,
    }


def _yokki_blocked_set(conn, uid: int) -> set[int]:
    out = set()
    if hasattr(conn, "_conn"):
        cur = conn._conn.cursor()
        try:
            cur.execute("SAVEPOINT yokki_blk_set")
            cur.execute(
                "SELECT blocker_id, blocked_id FROM user_blocks WHERE blocker_id = %s OR blocked_id = %s",
                (uid, uid),
            )
            for r in cur.fetchall():
                out.add(r[1] if r[0] == uid else r[0])
            cur.execute("RELEASE SAVEPOINT yokki_blk_set")
        except Exception:
            try:
                cur.execute("ROLLBACK TO SAVEPOINT yokki_blk_set")
                cur.execute("RELEASE SAVEPOINT yokki_blk_set")
            except Exception:
                pass
    else:
        try:
            for r in conn.execute(
                "SELECT blocker_id, blocked_id FROM user_blocks WHERE blocker_id = ? OR blocked_id = ?",
                (uid, uid),
            ).fetchall():
                out.add(r["blocked_id"] if r["blocker_id"] == uid else r["blocker_id"])
        except Exception:
            pass
    return out


def _yokki_is_accepted_friend(conn, a: int, b: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM friendships WHERE status = 'accepted' AND ((user_id = ? AND friend_id = ?) OR (user_id = ? AND friend_id = ?)) LIMIT 1",
        (a, b, b, a),
    ).fetchone()
    return row is not None


# Social Graph (Friends & Follows)
@app.get("/api/users")
def list_users(u: dict = Depends(get_current_user)):
    conn = get_db()
    try:
        uid = u["id"]
        rows = conn.execute(
            "SELECT id, username, display_name, role, avatar_url, bio, status_text FROM users WHERE id != ? ORDER BY id ASC",
            (uid,),
        ).fetchall()
        if not rows:
            return []

        following_rows = conn.execute(
            "SELECT following_id FROM follows WHERE follower_id = ?",
            (uid,),
        ).fetchall()
        following_set = {r["following_id"] for r in following_rows}

        fs_rows = conn.execute(
            "SELECT user_id, friend_id, status FROM friendships WHERE user_id = ? OR friend_id = ?",
            (uid, uid),
        ).fetchall()
        fs_map = {}
        for fr in fs_rows:
            a, b, st = fr["user_id"], fr["friend_id"], fr["status"]
            other = b if a == uid else (a if b == uid else None)
            if other is None:
                continue
            if st == "accepted":
                fs_map[other] = "accepted"
            elif st == "pending" and other not in fs_map:
                if a == uid and b == other:
                    fs_map[other] = "pending_sent"
                elif b == uid and a == other:
                    fs_map[other] = "pending_received"

        streak_rows = conn.execute(
            "SELECT pair_id, count, last_active_date FROM streaks WHERE pair_id LIKE ? OR pair_id LIKE ?",
            (f"{uid}:%", f"%:{uid}"),
        ).fetchall()
        streak_map = {
            sr["pair_id"]: {"count": sr["count"], "last_active_date": sr["last_active_date"]}
            for sr in streak_rows
        }

        blocked_set = _yokki_blocked_set(conn, uid)
        result = []
        for r in rows:
            other_id = r["id"]
            if other_id in blocked_set:
                continue
            item = dict(r)
            fs_st = fs_map.get(other_id, "none")
            is_fr = (fs_st == "accepted")
            item["online"] = (other_id in clients) if is_fr else False
            lo, hi = (uid, other_id) if uid < other_id else (other_id, uid)
            item["streak"] = (
                streak_map.get(f"{lo}:{hi}", {"count": 0, "last_active_date": None})
                if is_fr
                else {"count": 0, "last_active_date": None}
            )
            item["friendship_status"] = fs_st
            item["is_following"] = other_id in following_set
            result.append(item)
        return result
    finally:
        conn.close()


@app.get("/api/friends")
def get_friends(u: dict = Depends(get_current_user)):
    conn = get_db()
    accepted = conn.execute(
        """
        SELECT u.id, u.username, u.display_name, u.avatar_url, u.role, u.status_text
        FROM friendships f
        JOIN users u ON u.id = CASE WHEN f.user_id = ? THEN f.friend_id ELSE f.user_id END
        WHERE f.status = 'accepted' AND (f.user_id = ? OR f.friend_id = ?)
        ORDER BY u.display_name ASC
        """,
        (u["id"], u["id"], u["id"]),
    ).fetchall()
    incoming = conn.execute(
        """
        SELECT u.id, u.username, u.display_name, u.avatar_url, u.role, f.created_at
        FROM friendships f JOIN users u ON u.id = f.user_id
        WHERE f.friend_id = ? AND f.status = 'pending'
        ORDER BY f.id DESC
        """,
        (u["id"],),
    ).fetchall()
    outgoing = conn.execute(
        """
        SELECT u.id, u.username, u.display_name, u.avatar_url, u.role, f.created_at
        FROM friendships f JOIN users u ON u.id = f.friend_id
        WHERE f.user_id = ? AND f.status = 'pending'
        ORDER BY f.id DESC
        """,
        (u["id"],),
    ).fetchall()
    conn.close()
    return {
        "friends": [{**dict(r), "online": r["id"] in clients} for r in accepted],
        "incoming": [dict(r) for r in incoming],
        "outgoing": [dict(r) for r in outgoing],
    }


async def _notify_friend_update(user_a: int, user_b: int):
    payload = {"type": "friend_update", "users": [user_a, user_b]}
    await ws_send_safe(user_a, payload)
    await ws_send_safe(user_b, payload)


@app.post("/api/friends/request/{target_id}")
async def send_friend_request(target_id: int, u: dict = Depends(get_current_user)):
    if target_id == u["id"]:
        raise HTTPException(status_code=400, detail="Không thể tự kết bạn với chính mình")
    conn = get_db()
    target = conn.execute("SELECT id, display_name FROM users WHERE id = ?", (target_id,)).fetchone()
    if not target:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy người dùng")
    status = get_friendship_status(conn, u["id"], target_id)
    if status == "accepted":
        conn.close()
        return {"status": "accepted"}
    if status == "pending_sent":
        conn.close()
        return {"status": "pending_sent"}
    if status == "pending_received":
        conn.execute(
            "UPDATE friendships SET status = 'accepted' WHERE user_id = ? AND friend_id = ?",
            (target_id, u["id"]),
        )
        conn.commit()
        conn.close()
        await _notify_friend_update(u["id"], target_id)
        await push_notification(
            target_id,
            u,
            "friend_accept",
            "Đã trở thành bạn bè",
            f"{u['display_name']} đã chấp nhận lời mời kết bạn",
            link_tab="profile",
            target_type="user",
            target_id=u["id"],
        )
        return {"status": "accepted"}
    allow_row = conn.execute("SELECT value FROM system_settings WHERE key = 'allow_stranger_friend'").fetchone()
    if allow_row and allow_row["value"] == "0" and u["role"] != "owner":
        conn.close()
        raise HTTPException(status_code=403, detail="Quản trị viên đã tạm tắt kết bạn mới")
    conn.execute(
        "INSERT OR IGNORE INTO friendships (user_id, friend_id, status, created_at) VALUES (?, ?, 'pending', ?)",
        (u["id"], target_id, now_iso()),
    )
    conn.commit()
    conn.close()
    await _notify_friend_update(u["id"], target_id)
    await push_notification(
        target_id,
        u,
        "friend_request",
        "Lời mời kết bạn",
        f"{u['display_name']} (@{u['username']}) muốn kết bạn với bạn",
        link_tab="feed",
        target_type="user",
        target_id=u["id"],
    )
    return {"status": "pending_sent"}


@app.post("/api/friends/accept/{requester_id}")
async def accept_friend_request(requester_id: int, u: dict = Depends(get_current_user)):
    conn = get_db()
    row = conn.execute(
        "SELECT id FROM friendships WHERE user_id = ? AND friend_id = ? AND status = 'pending'",
        (requester_id, u["id"]),
    ).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy lời mời kết bạn")
    conn.execute("UPDATE friendships SET status = 'accepted' WHERE id = ?", (row["id"],))
    conn.commit()
    conn.close()
    await _notify_friend_update(u["id"], requester_id)
    await push_notification(
        requester_id,
        u,
        "friend_accept",
        "Lời mời được chấp nhận",
        f"{u['display_name']} đã đồng ý kết bạn với bạn",
        link_tab="profile",
        target_type="user",
        target_id=u["id"],
    )
    return {"status": "accepted"}


@app.post("/api/friends/reject/{requester_id}")
async def reject_friend_request(requester_id: int, u: dict = Depends(get_current_user)):
    conn = get_db()
    conn.execute(
        """
        DELETE FROM friendships
        WHERE status = 'pending' AND ((user_id = ? AND friend_id = ?) OR (user_id = ? AND friend_id = ?))
        """,
        (requester_id, u["id"], u["id"], requester_id),
    )
    conn.commit()
    conn.close()
    await _notify_friend_update(u["id"], requester_id)
    return {"status": "none"}


@app.delete("/api/friends/{target_id}")
async def remove_friend(target_id: int, u: dict = Depends(get_current_user)):
    conn = get_db()
    conn.execute(
        "DELETE FROM friendships WHERE (user_id = ? AND friend_id = ?) OR (user_id = ? AND friend_id = ?)",
        (u["id"], target_id, target_id, u["id"]),
    )
    conn.commit()
    conn.close()
    await _notify_friend_update(u["id"], target_id)
    return {"status": "none"}


@app.post("/api/follow/{target_id}")
async def toggle_follow(target_id: int, u: dict = Depends(get_current_user)):
    if target_id == u["id"]:
        raise HTTPException(status_code=400, detail="Không thể tự theo dõi chính mình")
    conn = get_db()
    if not conn.execute("SELECT 1 FROM users WHERE id = ?", (target_id,)).fetchone():
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy người dùng")
    exists = conn.execute(
        "SELECT 1 FROM follows WHERE follower_id = ? AND following_id = ?",
        (u["id"], target_id),
    ).fetchone()
    if exists:
        conn.execute("DELETE FROM follows WHERE follower_id = ? AND following_id = ?", (u["id"], target_id))
        following = False
    else:
        conn.execute(
            "INSERT OR IGNORE INTO follows (follower_id, following_id, created_at) VALUES (?, ?, ?)",
            (u["id"], target_id, now_iso()),
        )
        following = True
    conn.commit()
    follower_count = conn.execute("SELECT COUNT(*) FROM follows WHERE following_id = ?", (target_id,)).fetchone()[0]
    conn.close()
    await _notify_friend_update(u["id"], target_id)
    if following:
        await push_notification(
            target_id,
            u,
            "follow",
            "Người theo dõi mới",
            f"{u['display_name']} đã bắt đầu theo dõi bạn",
            link_tab="profile",
            target_type="user",
            target_id=u["id"],
        )
    return {"following": following, "follower_count": follower_count}


# Notifications API
@app.get("/api/notifications")
def list_notifications(
    limit: int = Query(default=40, ge=1, le=100),
    u: dict = Depends(get_current_user),
):
    conn = get_db()
    rows = conn.execute(
        """
        SELECT n.id, n.user_id, n.actor_id, n.notif_type, n.title, n.body,
               n.link_tab, n.target_type, n.target_id, n.is_read, n.created_at,
               u.display_name AS actor_name, u.username AS actor_username, u.avatar_url AS actor_avatar
        FROM notifications n
        LEFT JOIN users u ON u.id = n.actor_id
        WHERE n.user_id = ?
        ORDER BY n.id DESC
        LIMIT ?
        """,
        (u["id"], limit),
    ).fetchall()
    unread = conn.execute(
        "SELECT COUNT(*) FROM notifications WHERE user_id = ? AND is_read = 0",
        (u["id"],),
    ).fetchone()[0]
    conn.close()
    return {"notifications": [dict(r) for r in rows], "unread_count": unread}


@app.post("/api/notifications/read")
def mark_notifications_read(body: NotificationReadBody, u: dict = Depends(get_current_user)):
    conn = get_db()
    if body.notification_id:
        conn.execute(
            "UPDATE notifications SET is_read = 1 WHERE id = ? AND user_id = ?",
            (body.notification_id, u["id"]),
        )
    else:
        conn.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ?", (u["id"],))
    conn.commit()
    unread = conn.execute(
        "SELECT COUNT(*) FROM notifications WHERE user_id = ? AND is_read = 0",
        (u["id"],),
    ).fetchone()[0]
    conn.close()
    return {"unread_count": unread}


# Chat & Streaks API
def _load_message_reactions(conn: sqlite3.Connection, message_ids: list[int]) -> dict[int, list[dict]]:
    if not message_ids:
        return {}
    placeholders = ",".join("?" for _ in message_ids)
    rows = conn.execute(
        f"SELECT message_id, user_id, emoji FROM message_reactions WHERE message_id IN ({placeholders})",
        message_ids,
    ).fetchall()
    grouped: dict[int, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        grouped[r["message_id"]][r["emoji"]].append(r["user_id"])
    result: dict[int, list[dict]] = {}
    for mid, emojis in grouped.items():
        result[mid] = [{"emoji": e, "user_ids": uids, "count": len(uids)} for e, uids in emojis.items()]
    return result


@app.get("/api/messages/{peer_id}")
def get_messages(peer_id: int, u: dict = Depends(get_current_user)):
    conn = get_db()
    rows = conn.execute(
        """
        SELECT id, sender_id, receiver_id, content, attachment_url, is_read, is_recalled, created_at
        FROM messages
        WHERE (sender_id = ? AND receiver_id = ?) OR (sender_id = ? AND receiver_id = ?)
        ORDER BY id ASC
        """,
        (u["id"], peer_id, peer_id, u["id"]),
    ).fetchall()
    mids = [r["id"] for r in rows]
    reactions_map = _load_message_reactions(conn, mids)
    messages = []
    for r in rows:
        item = dict(r)
        if item["is_recalled"]:
            item["content"] = "Tin nhắn đã được thu hồi"
            item["attachment_url"] = ""
        item["reactions"] = reactions_map.get(r["id"], [])
        messages.append(item)
    is_fr = _yokki_is_accepted_friend(conn, u["id"], peer_id)
    streak = get_streak(conn, u["id"], peer_id) if is_fr else {"count": 0, "last_active_date": None}
    conn.close()
    return {"messages": messages, "streak": streak, "is_friend": is_fr}


@app.post("/api/messages/{message_id}/reaction")
async def toggle_message_reaction(message_id: int, body: ReactionBody, u: dict = Depends(get_current_user)):
    emoji = body.emoji.strip()[:8]
    if not emoji:
        raise HTTPException(status_code=400, detail="Biểu tượng cảm xúc không hợp lệ")
    conn = get_db()
    msg = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
    if not msg:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy tin nhắn")
    if u["id"] not in (msg["sender_id"], msg["receiver_id"]):
        conn.close()
        raise HTTPException(status_code=403, detail="Bạn không thuộc hội thoại này")
    exists = conn.execute(
        "SELECT 1 FROM message_reactions WHERE message_id = ? AND user_id = ? AND emoji = ?",
        (message_id, u["id"], emoji),
    ).fetchone()
    if exists:
        conn.execute(
            "DELETE FROM message_reactions WHERE message_id = ? AND user_id = ? AND emoji = ?",
            (message_id, u["id"], emoji),
        )
    else:
        conn.execute(
            "INSERT OR IGNORE INTO message_reactions (message_id, user_id, emoji, created_at) VALUES (?, ?, ?, ?)",
            (message_id, u["id"], emoji, now_iso()),
        )
    conn.commit()
    reactions = _load_message_reactions(conn, [message_id]).get(message_id, [])
    conn.close()
    payload = {"type": "message_reaction", "message_id": message_id, "reactions": reactions}
    await ws_send_safe(msg["sender_id"], payload)
    await ws_send_safe(msg["receiver_id"], payload)
    return {"message_id": message_id, "reactions": reactions}


@app.delete("/api/messages/{message_id}")
async def recall_message(message_id: int, u: dict = Depends(get_current_user)):
    conn = get_db()
    msg = conn.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
    if not msg:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy tin nhắn")
    if msg["sender_id"] != u["id"]:
        conn.close()
        raise HTTPException(status_code=403, detail="Chỉ người gửi mới có thể thu hồi tin nhắn")
    old_attachment = msg["attachment_url"]
    conn.execute(
        "UPDATE messages SET content = 'Tin nhắn đã được thu hồi', attachment_url = '', is_recalled = 1 WHERE id = ?",
        (message_id,),
    )
    conn.commit()
    conn.close()
    if old_attachment:
        _remove_local_media(old_attachment)
    payload = {"type": "message_recalled", "message_id": message_id}
    await ws_send_safe(msg["sender_id"], payload)
    await ws_send_safe(msg["receiver_id"], payload)
    return {"ok": True}


@app.websocket("/ws/{user_id}")
async def ws_endpoint(websocket: WebSocket, user_id: int):
    await websocket.accept()
    was_online = bool(clients.get(user_id))
    clients.setdefault(user_id, set()).add(websocket)
    if not was_online:
        await broadcast_presence(user_id, True)
    try:
        while True:
            data = await websocket.receive_json()
            msg_type = data.get("type")
            peer_id = int(data.get("to", 0) or 0)

            if msg_type == "message" and peer_id:
                content = str(data.get("content", "")).strip()
                attachment_url = str(data.get("attachment_url", "")).strip()
                if not content and not attachment_url:
                    continue
                created = now_iso()
                conn = get_db()
                if peer_id in _yokki_blocked_set(conn, user_id):
                    conn.close()
                    continue
                is_fr = _yokki_is_accepted_friend(conn, user_id, peer_id)
                cur = conn.execute(
                    "INSERT INTO messages (sender_id, receiver_id, content, attachment_url, created_at) VALUES (?, ?, ?, ?, ?)",
                    (user_id, peer_id, content, attachment_url, created),
                )
                streak_count = update_streak(conn, user_id, peer_id) if is_fr else 0
                conn.commit()
                msg_id = cur.lastrowid
                conn.close()
                payload = {
                    "type": "message",
                    "message": {
                        "id": msg_id,
                        "sender_id": user_id,
                        "receiver_id": peer_id,
                        "content": content,
                        "attachment_url": attachment_url,
                        "is_read": 0,
                        "is_recalled": 0,
                        "reactions": [],
                        "created_at": created,
                    },
                    "streak": {"count": streak_count, "kept_today": True},
                }
                await ws_send_safe(user_id, payload)
                await ws_send_safe(peer_id, payload)
            elif msg_type == "typing" and peer_id:
                await ws_send_safe(peer_id, {
                    "type": "typing",
                    "from": user_id,
                    "is_typing": bool(data.get("is_typing")),
                })
            elif msg_type == "read" and peer_id:
                conn = get_db()
                conn.execute(
                    "UPDATE messages SET is_read = 1 WHERE sender_id = ? AND receiver_id = ? AND is_read = 0",
                    (peer_id, user_id),
                )
                conn.commit()
                conn.close()
                await ws_send_safe(peer_id, {"type": "read", "from": user_id})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        group = clients.get(user_id)
        if group and websocket in group:
            group.discard(websocket)
            if not group:
                clients.pop(user_id, None)
                await broadcast_presence(user_id, False)


# Admin / Owner API
def require_owner(u: dict = Depends(get_current_user)):
    if u["role"] != "owner":
        raise HTTPException(status_code=403, detail="Chỉ Owner mới có quyền truy cập")
    return u


@app.get("/api/admin/stats")
def admin_stats(owner: dict = Depends(require_owner)):
    conn = get_db()
    total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    total_posts = conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
    total_shorts = conn.execute("SELECT COUNT(*) FROM short_videos").fetchone()[0]
    total_voice = conn.execute("SELECT COUNT(*) FROM voice_rooms").fetchone()[0]
    settings_rows = conn.execute("SELECT key, value FROM system_settings").fetchall()
    conn.close()
    return {
        "total_users": total_users,
        "online_users": len(clients),
        "total_posts": total_posts,
        "total_shorts": total_shorts,
        "total_voice_rooms": total_voice,
        "settings": {r["key"]: r["value"] for r in settings_rows},
    }


@app.get("/api/admin/users")
def admin_list_users(owner: dict = Depends(require_owner)):
    conn = get_db()
    rows = conn.execute(
        "SELECT id, username, display_name, role, is_locked, created_at FROM users ORDER BY id ASC"
    ).fetchall()
    result = []
    for r in rows:
        item = dict(r)
        item["online"] = r["id"] in clients
        max_streak = conn.execute(
            "SELECT MAX(count) FROM streaks WHERE pair_id LIKE ? OR pair_id LIKE ?",
            (f"{r['id']}_%", f"%_{r['id']}"),
        ).fetchone()[0]
        item["max_streak"] = max_streak or 0
        result.append(item)
    conn.close()
    return result


@app.post("/api/admin/users/{user_id}/role")
def admin_set_role(user_id: int, body: RoleBody, owner: dict = Depends(require_owner)):
    if user_id == owner["id"]:
        raise HTTPException(status_code=400, detail="Không thể đổi quyền của chính mình")
    if body.role not in ("user", "mod"):
        raise HTTPException(status_code=400, detail="Role không hợp lệ")
    conn = get_db()
    conn.execute("UPDATE users SET role = ? WHERE id = ?", (body.role, user_id))
    conn.commit()
    conn.close()
    return {"ok": True}


@app.post("/api/admin/users/{user_id}/lock")
def admin_toggle_lock(user_id: int, owner: dict = Depends(require_owner)):
    if user_id == owner["id"]:
        raise HTTPException(status_code=400, detail="Không thể tự khóa tài khoản Owner")
    conn = get_db()
    row = conn.execute("SELECT is_locked FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy người dùng")
    new_val = 0 if row["is_locked"] else 1
    conn.execute("UPDATE users SET is_locked = ? WHERE id = ?", (new_val, user_id))
    conn.commit()
    conn.close()
    return {"is_locked": new_val}


@app.post("/api/admin/users/{user_id}/reset-streak")
def admin_reset_streak(user_id: int, owner: dict = Depends(require_owner)):
    conn = get_db()
    conn.execute(
        "DELETE FROM streaks WHERE pair_id LIKE ? OR pair_id LIKE ?",
        (f"{user_id}_%", f"%_{user_id}"),
    )
    conn.commit()
    conn.close()
    return {"ok": True}


@app.post("/api/admin/settings")
def admin_update_setting(body: SettingBody, owner: dict = Depends(require_owner)):
    conn = get_db()
    conn.execute(
        "INSERT INTO system_settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (body.key, body.value),
    )
    conn.commit()
    conn.close()
    return {"ok": True}


# Voice Rooms & WebRTC Signaling
def user_can_join_room(conn: sqlite3.Connection, room: sqlite3.Row, user: dict) -> bool:
    if not room["is_private"]:
        return True
    if user["id"] == room["owner_id"] or user["role"] == "owner":
        return True
    inv = conn.execute(
        "SELECT 1 FROM voice_invites WHERE room_id = ? AND user_id = ?",
        (room["id"], user["id"]),
    ).fetchone()
    return bool(inv)


def room_members_snapshot(room_id: int) -> list[dict]:
    members = voice_state.get(room_id, {})
    return [
        {
            "user_id": uid,
            "display_name": m["display_name"],
            "username": m["username"],
            "avatar_url": m.get("avatar_url", ""),
            "muted": m["muted"],
            "deafened": m["deafened"],
            "speaking": m["speaking"],
            "audio_level": m.get("audio_level", 0),
            "screen_sharing": m.get("screen_sharing", False),
        }
        for uid, m in members.items()
    ]


async def broadcast_room(room_id: int, payload: dict, exclude_id: Optional[int] = None):
    for uid, m in list(voice_state.get(room_id, {}).items()):
        if exclude_id is not None and uid == exclude_id:
            continue
        try:
            await m["ws"].send_json(payload)
        except Exception:
            pass


def _cancel_empty_cleanup(room_id: int):
    task = empty_room_tasks.pop(room_id, None)
    if task and not task.done():
        task.cancel()


async def _schedule_empty_cleanup(room_id: int):
    try:
        await asyncio.sleep(EMPTY_ROOM_CLEANUP_SECONDS)
        if not voice_state.get(room_id):
            voice_state.pop(room_id, None)
            conn = get_db()
            conn.execute("DELETE FROM voice_rooms WHERE id = ?", (room_id,))
            conn.commit()
            conn.close()
    except asyncio.CancelledError:
        pass
    finally:
        empty_room_tasks.pop(room_id, None)


@app.get("/api/voice/rooms")
def list_voice_rooms(u: dict = Depends(get_current_user)):
    conn = get_db()
    rows = conn.execute(
        """
        SELECT v.id, v.owner_id, v.name, v.is_private, v.created_at,
               u.display_name AS owner_name, u.username AS owner_username
        FROM voice_rooms v
        JOIN users u ON u.id = v.owner_id
        ORDER BY v.id DESC
        """
    ).fetchall()
    rooms = []
    for r in rows:
        item = dict(r)
        item["can_join"] = user_can_join_room(conn, r, u)
        item["member_count"] = len(voice_state.get(r["id"], {}))
        inv_rows = conn.execute(
            """
            SELECT u.id, u.username, u.display_name
            FROM voice_invites vi JOIN users u ON u.id = vi.user_id
            WHERE vi.room_id = ?
            """,
            (r["id"],),
        ).fetchall()
        item["invited_users"] = [dict(ir) for ir in inv_rows]
        rooms.append(item)
    my_room = conn.execute(
        "SELECT id, owner_id, name, is_private, created_at FROM voice_rooms WHERE owner_id = ?",
        (u["id"],),
    ).fetchone()
    conn.close()
    return {
        "rooms": rooms,
        "my_room": dict(my_room) if my_room else None,
    }


@app.post("/api/voice/rooms")
def create_voice_room(body: VoiceRoomBody, u: dict = Depends(get_current_user)):
    name = body.name.strip()
    if len(name) < 2:
        raise HTTPException(status_code=400, detail="Tên phòng phải từ 2 ký tự trở lên")
    conn = get_db()
    try:
        cur = conn.execute(
            "INSERT INTO voice_rooms (owner_id, name, is_private, created_at) VALUES (?, ?, ?, ?)",
            (u["id"], name[:60], 1 if body.is_private else 0, now_iso()),
        )
        conn.commit()
        room_id = cur.lastrowid
    except DB_INTEGRITY_ERRORS:
        conn.close()
        raise HTTPException(status_code=409, detail="Mỗi tài khoản chỉ được tạo tối đa 1 phòng Voice")
    conn.close()
    return {"id": room_id, "name": name[:60], "is_private": 1 if body.is_private else 0}


class VoiceRoomRenameBody(BaseModel):
    name: str


@app.post("/api/voice/rooms/{room_id}/rename")
async def rename_voice_room(room_id: int, body: VoiceRoomRenameBody, u: dict = Depends(get_current_user)):
    name = body.name.strip()
    if len(name) < 2:
        raise HTTPException(status_code=400, detail="Tên phòng phải từ 2 ký tự trở lên")
    conn = get_db()
    room = conn.execute("SELECT * FROM voice_rooms WHERE id = ?", (room_id,)).fetchone()
    if not room:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy phòng")
    if room["owner_id"] != u["id"] and u["role"] != "owner":
        conn.close()
        raise HTTPException(status_code=403, detail="Chỉ chủ phòng mới đổi được tên")
    clean_name = name[:60]
    conn.execute("UPDATE voice_rooms SET name = ? WHERE id = ?", (clean_name, room_id))
    conn.commit()
    conn.close()
    await broadcast_room(room_id, {"type": "room_renamed", "room_id": room_id, "name": clean_name})
    return {"id": room_id, "name": clean_name}


@app.post("/api/voice/rooms/{room_id}/toggle-privacy")
def toggle_voice_privacy(room_id: int, u: dict = Depends(get_current_user)):
    conn = get_db()
    room = conn.execute("SELECT * FROM voice_rooms WHERE id = ?", (room_id,)).fetchone()
    if not room:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy phòng")
    if room["owner_id"] != u["id"] and u["role"] != "owner":
        conn.close()
        raise HTTPException(status_code=403, detail="Chỉ chủ phòng mới đổi được chế độ")
    new_val = 0 if room["is_private"] else 1
    conn.execute("UPDATE voice_rooms SET is_private = ? WHERE id = ?", (new_val, room_id))
    conn.commit()
    conn.close()
    return {"is_private": new_val}


@app.post("/api/voice/rooms/{room_id}/invite")
async def invite_to_voice(room_id: int, body: InviteBody, u: dict = Depends(get_current_user)):
    username = body.username.strip().lower().lstrip("@")
    conn = get_db()
    room = conn.execute("SELECT * FROM voice_rooms WHERE id = ?", (room_id,)).fetchone()
    if not room:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy phòng")
    if room["owner_id"] != u["id"] and u["role"] != "owner":
        conn.close()
        raise HTTPException(status_code=403, detail="Chỉ chủ phòng mới mời được người khác")
    target = conn.execute("SELECT id, username, display_name FROM users WHERE username = ?", (username,)).fetchone()
    if not target:
        conn.close()
        raise HTTPException(status_code=404, detail=f"Không tìm thấy @{username}")
    conn.execute(
        "INSERT OR IGNORE INTO voice_invites (room_id, user_id) VALUES (?, ?)",
        (room_id, target["id"]),
    )
    conn.commit()
    conn.close()
    await ws_send_safe(
        target["id"],
        {
            "type": "voice_invite",
            "room_id": room_id,
            "room_name": room["name"],
            "from_name": u["display_name"],
            "from_username": u["username"],
        },
    )
    await push_notification(
        target["id"],
        u,
        "voice_invite",
        "Lời mời phòng Voice",
        f"{u['display_name']} mời bạn vào phòng {room['name']}",
        link_tab="voice",
        target_type="room",
        target_id=room_id,
    )
    return {"invited": dict(target)}


@app.post("/api/voice/rooms/{room_id}/kick/{target_id}")
async def kick_from_voice(room_id: int, target_id: int, u: dict = Depends(get_current_user)):
    conn = get_db()
    room = conn.execute("SELECT * FROM voice_rooms WHERE id = ?", (room_id,)).fetchone()
    conn.close()
    if not room:
        raise HTTPException(status_code=404, detail="Không tìm thấy phòng")
    if room["owner_id"] != u["id"] and u["role"] != "owner":
        raise HTTPException(status_code=403, detail="Chỉ chủ phòng mới có quyền mời ra")
    if target_id == room["owner_id"]:
        raise HTTPException(status_code=400, detail="Không thể mời chủ phòng ra")
    target = voice_state.get(room_id, {}).pop(target_id, None)
    if target:
        try:
            await target["ws"].send_json({"type": "kicked"})
            await target["ws"].close()
        except Exception:
            pass
        await broadcast_room(room_id, {"type": "members", "members": room_members_snapshot(room_id)})
    return {"ok": True}


@app.delete("/api/voice/rooms/{room_id}")
async def delete_voice_room(room_id: int, u: dict = Depends(get_current_user)):
    conn = get_db()
    room = conn.execute("SELECT * FROM voice_rooms WHERE id = ?", (room_id,)).fetchone()
    if not room:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy phòng")
    if room["owner_id"] != u["id"] and u["role"] != "owner":
        conn.close()
        raise HTTPException(status_code=403, detail="Bạn không có quyền xóa phòng này")
    conn.execute("DELETE FROM voice_rooms WHERE id = ?", (room_id,))
    conn.commit()
    conn.close()
    _cancel_empty_cleanup(room_id)
    await broadcast_room(room_id, {"type": "kicked"})
    voice_state.pop(room_id, None)
    return {"ok": True}


@app.websocket("/ws/voice/{room_id}/{user_id}")
async def ws_voice(websocket: WebSocket, room_id: int, user_id: int):
    await websocket.accept()
    conn = get_db()
    room = conn.execute("SELECT * FROM voice_rooms WHERE id = ?", (room_id,)).fetchone()
    user = conn.execute(
        "SELECT id, username, display_name, avatar_url, role, is_locked FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    if not room or not user or user["is_locked"] or not user_can_join_room(conn, room, dict(user)):
        conn.close()
        await websocket.send_json({"type": "error", "detail": "Phòng riêng tư: bạn chưa được mời"})
        await websocket.close()
        return
    conn.close()

    _cancel_empty_cleanup(room_id)
    voice_state.setdefault(room_id, {})
    voice_state[room_id][user_id] = {
        "ws": websocket,
        "display_name": user["display_name"],
        "username": user["username"],
        "avatar_url": user["avatar_url"] or "",
        "muted": False,
        "deafened": False,
        "speaking": False,
        "audio_level": 0,
        "screen_sharing": False,
    }

    await broadcast_room(room_id, {"type": "members", "members": room_members_snapshot(room_id)})
    await broadcast_room(room_id, {"type": "peer_joined", "user_id": user_id}, exclude_id=user_id)

    try:
        while True:
            data = await websocket.receive_json()
            msg_type = data.get("type")

            if msg_type == "state":
                entry = voice_state.get(room_id, {}).get(user_id)
                if entry:
                    for flag in ("muted", "deafened", "speaking", "screen_sharing"):
                        if flag in data:
                            entry[flag] = bool(data[flag])
                    if "audio_level" in data:
                        try:
                            entry["audio_level"] = max(0, min(100, int(data["audio_level"])))
                        except (TypeError, ValueError):
                            pass
                    await broadcast_room(room_id, {"type": "members", "members": room_members_snapshot(room_id)})

            elif msg_type in ("offer", "answer", "ice"):
                target_id = int(data.get("to", 0) or 0)
                target = voice_state.get(room_id, {}).get(target_id)
                if target:
                    try:
                        await target["ws"].send_json({
                            "type": msg_type,
                            "from": user_id,
                            "sdp": data.get("sdp"),
                            "candidate": data.get("candidate"),
                        })
                    except Exception:
                        pass
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        if room_id in voice_state and voice_state[room_id].get(user_id, {}).get("ws") is websocket:
            voice_state[room_id].pop(user_id, None)
            await broadcast_room(room_id, {"type": "peer_left", "user_id": user_id})
            await broadcast_room(room_id, {"type": "members", "members": room_members_snapshot(room_id)})
            if not voice_state[room_id] and room_id not in empty_room_tasks:
                empty_room_tasks[room_id] = asyncio.create_task(_schedule_empty_cleanup(room_id))


# Profile API
@app.get("/api/profile")
def get_my_profile(u: dict = Depends(get_current_user)):
    conn = get_db()
    uid = u["id"]
    post_count = conn.execute("SELECT COUNT(*) FROM posts WHERE user_id = ?", (uid,)).fetchone()[0]
    short_count = conn.execute("SELECT COUNT(*) FROM short_videos WHERE user_id = ?", (uid,)).fetchone()[0]
    max_streak = conn.execute(
        "SELECT COALESCE(MAX(count), 0) FROM streaks WHERE pair_id LIKE ? OR pair_id LIKE ?",
        (f"{uid}_%", f"%_{uid}"),
    ).fetchone()[0]
    friend_count = conn.execute(
        "SELECT COUNT(*) FROM friendships WHERE status = 'accepted' AND (user_id = ? OR friend_id = ?)",
        (uid, uid),
    ).fetchone()[0]
    follower_count = conn.execute("SELECT COUNT(*) FROM follows WHERE following_id = ?", (uid,)).fetchone()[0]
    following_count = conn.execute("SELECT COUNT(*) FROM follows WHERE follower_id = ?", (uid,)).fetchone()[0]
    saved_count = conn.execute("SELECT COUNT(*) FROM bookmarks WHERE user_id = ?", (uid,)).fetchone()[0]
    conn.close()
    return {
        "id": uid,
        "username": u["username"],
        "email": u["email"],
        "display_name": u["display_name"],
        "role": u["role"],
        "avatar_url": u["avatar_url"] or "",
        "cover_url": u.get("cover_url") or "",
        "bio": u.get("bio") or "",
        "status_text": u.get("status_text") or "online",
        "created_at": u["created_at"],
        "post_count": post_count,
        "short_count": short_count,
        "max_streak": max_streak,
        "friend_count": friend_count,
        "follower_count": follower_count,
        "following_count": following_count,
        "saved_count": saved_count,
    }


@app.get("/api/users/{target_id}/profile")
def get_user_profile(target_id: int, u: dict = Depends(get_current_user)):
    conn = get_db()
    target = conn.execute(
        "SELECT id, username, display_name, role, avatar_url, cover_url, bio, status_text, created_at FROM users WHERE id = ?",
        (target_id,),
    ).fetchone()
    if not target:
        conn.close()
        raise HTTPException(status_code=404, detail="Không tìm thấy người dùng")
    fr_status = get_friendship_status(conn, u["id"], target_id)
    is_following = bool(
        conn.execute(
            "SELECT 1 FROM follows WHERE follower_id = ? AND following_id = ?",
            (u["id"], target_id),
        ).fetchone()
    )
    post_count = conn.execute("SELECT COUNT(*) FROM posts WHERE user_id = ?", (target_id,)).fetchone()[0]
    short_count = conn.execute("SELECT COUNT(*) FROM short_videos WHERE user_id = ?", (target_id,)).fetchone()[0]
    friend_count = conn.execute(
        "SELECT COUNT(*) FROM friendships WHERE status = 'accepted' AND (user_id = ? OR friend_id = ?)",
        (target_id, target_id),
    ).fetchone()[0]
    follower_count = conn.execute("SELECT COUNT(*) FROM follows WHERE following_id = ?", (target_id,)).fetchone()[0]
    following_count = conn.execute("SELECT COUNT(*) FROM follows WHERE follower_id = ?", (target_id,)).fetchone()[0]
    posts_rows = conn.execute(
        f"""
        {_post_select_sql()}
        WHERE p.user_id = ? AND (p.privacy = 'public' OR p.user_id = ? OR (p.privacy = 'friends' AND ? = 1))
        ORDER BY p.id DESC LIMIT 30
        """,
        (u["id"], u["id"], target_id, u["id"], 1 if fr_status == "accepted" else 0),
    ).fetchall()
    shorts_rows = conn.execute(
        f"{_short_select_sql()} WHERE s.user_id = ? ORDER BY s.id DESC LIMIT 30",
        (u["id"], u["id"], target_id),
    ).fetchall()
    streak = get_streak(conn, u["id"], target_id)
    conn.close()
    return {
        **dict(target),
        "online": target_id in clients,
        "friendship_status": fr_status,
        "is_following": is_following,
        "streak": streak,
        "post_count": post_count,
        "short_count": short_count,
        "friend_count": friend_count,
        "follower_count": follower_count,
        "following_count": following_count,
        "posts": [dict(r) for r in posts_rows],
        "shorts": [dict(r) for r in shorts_rows],
    }


@app.put("/api/profile")
def update_my_profile(body: ProfileUpdateBody, u: dict = Depends(get_current_user)):
    conn = get_db()
    display_name = (body.display_name if body.display_name is not None else u["display_name"]).strip()[:60] or u["username"]
    bio = (body.bio if body.bio is not None else (u.get("bio") or "")).strip()[:240]
    status_text = (body.status_text if body.status_text is not None else (u.get("status_text") or "online")).strip()[:60]
    avatar_url = body.avatar_url if body.avatar_url is not None else (u.get("avatar_url") or "")
    cover_url = body.cover_url if body.cover_url is not None else (u.get("cover_url") or "")
    conn.execute(
        "UPDATE users SET display_name = ?, bio = ?, status_text = ?, avatar_url = ?, cover_url = ? WHERE id = ?",
        (display_name, bio, status_text, avatar_url, cover_url, u["id"]),
    )
    conn.commit()
    conn.close()
    return {
        "id": u["id"],
        "username": u["username"],
        "email": u["email"],
        "display_name": display_name,
        "role": u["role"],
        "avatar_url": avatar_url,
        "cover_url": cover_url,
        "bio": bio,
        "status_text": status_text,
    }


# Static SPA Frontend
if (WEB_DIST / "assets").exists():
    app.mount("/assets", StaticFiles(directory=WEB_DIST / "assets"), name="web_assets")




# --- YOKKI EXT ROUTER (Phase 1) ---
from yokki_ext import register_yokki_ext
register_yokki_ext(app, get_db, get_current_user, now_iso, today_vn, UPLOAD_DIR, USE_POSTGRES)

from yokki_servers import register_yokki_servers
register_yokki_servers(app, get_db, get_current_user, now_iso, USE_POSTGRES)

from yokki_community import register_yokki_community
register_yokki_community(app, get_db, get_current_user, now_iso, USE_POSTGRES)

from yokki_live_studio import register_yokki_live_studio
register_yokki_live_studio(app, get_db, get_current_user, now_iso, USE_POSTGRES)

from yokki_social_plus import register_yokki_social_plus
register_yokki_social_plus(app, get_db, get_current_user, now_iso, USE_POSTGRES)

from yokki_server_bots import register_yokki_server_bots
register_yokki_server_bots(app, get_db, get_current_user, now_iso, USE_POSTGRES)

@app.get("/{full_path:path}")
def serve_spa(full_path: str):
    if full_path.startswith(("api/", "uploads/", "ws/")):
        raise HTTPException(status_code=404, detail="Not found")
    target = WEB_DIST / full_path
    if full_path and target.is_file():
        return FileResponse(target)
    index_file = WEB_DIST / "index.html"
    if index_file.is_file():
        return FileResponse(index_file)
    raise HTTPException(status_code=404, detail="Frontend dist not built")
