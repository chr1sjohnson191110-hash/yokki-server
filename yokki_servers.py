import json
import secrets
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel


class CreateServerBody(BaseModel):
    name: str
    description: str = ""
    icon: str = "⚡"


class JoinServerBody(BaseModel):
    invite_code: str


class CreateChannelBody(BaseModel):
    name: str
    kind: str = "text"  # text | voice | stage
    topic: str = ""


class UpdateRoleBody(BaseModel):
    user_id: int
    role: str  # owner | admin | mod | member


class CreateThreadBody(BaseModel):
    title: str
    channel_id: Optional[int] = None


class SendServerMessageBody(BaseModel):
    content: str
    thread_id: Optional[int] = None


ALLOWED_ROLES = {"owner", "admin", "mod", "member"}
ALLOWED_KINDS = {"text", "voice", "stage"}
ROLE_RANK = {"member": 1, "mod": 2, "admin": 3, "owner": 4}


def _slug_channel(raw: str) -> str:
    s = (raw or "").strip().lower()
    s = re.sub(r"\s+", "-", s)
    s = re.sub(r"[^a-z0-9_-]", "", s)
    return (s[:32] or "kenh-moi")


def register_yokki_servers(app, get_db, get_current_user, now_iso, use_postgres: bool = False):
    router = APIRouter(prefix="/api/ext/servers", tags=["yokki-servers"])

    def q(sql: str) -> str:
        if not use_postgres:
            return sql
        out, in_str = [], False
        for ch in sql:
            if ch == "'":
                in_str = not in_str
                out.append(ch)
            elif ch == "?" and not in_str:
                out.append("%s")
            else:
                out.append(ch)
        return "".join(out)

    def init_tables(conn):
        pk = "SERIAL PRIMARY KEY" if use_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
        stmts = [
            f"""
            CREATE TABLE IF NOT EXISTS yokki_servers (
                id {pk},
                name TEXT NOT NULL,
                description TEXT DEFAULT '',
                icon TEXT DEFAULT '⚡',
                invite_code TEXT NOT NULL,
                owner_id INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS yokki_server_members (
                id {pk},
                server_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                role TEXT DEFAULT 'member',
                joined_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS yokki_server_channels (
                id {pk},
                server_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                kind TEXT DEFAULT 'text',
                topic TEXT DEFAULT '',
                position INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS yokki_server_threads (
                id {pk},
                server_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                created_by INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS yokki_server_messages (
                id {pk},
                server_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                thread_id INTEGER,
                user_id INTEGER NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
        ]
        for st in stmts:
            conn.execute(q(st))
        conn.commit()

    def ensure_ready():
        conn = get_db()
        try:
            init_tables(conn)
            return conn
        except Exception:
            conn.close()
            raise

    def get_member_role(conn, server_id: int, user_id: int) -> Optional[str]:
        row = conn.execute(
            q("SELECT role FROM yokki_server_members WHERE server_id = ? AND user_id = ?"),
            (server_id, user_id),
        ).fetchone()
        return row["role"] if row else None

    def require_member(conn, server_id: int, user_id: int) -> str:
        role = get_member_role(conn, server_id, user_id)
        if not role:
            raise HTTPException(status_code=403, detail="Bạn chưa tham gia server này")
        return role

    @router.get("")
    def list_servers(u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            rows = conn.execute(
                q(
                    """
                    SELECT s.*, m.role AS my_role,
                           (SELECT COUNT(*) FROM yokki_server_members x WHERE x.server_id = s.id) AS member_count
                    FROM yokki_servers s
                    JOIN yokki_server_members m ON m.server_id = s.id
                    WHERE m.user_id = ?
                    ORDER BY s.id DESC
                    """
                ),
                (u["id"],),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @router.post("")
    def create_server(body: CreateServerBody, u: dict = Depends(get_current_user)):
        name = (body.name or "").strip()
        if len(name) < 2:
            raise HTTPException(status_code=400, detail="Tên server tối thiểu 2 ký tự")
        conn = ensure_ready()
        try:
            now_s = now_iso()
            code = secrets.token_hex(4).upper()
            desc = (body.description or "").strip()[:240]
            icon = (body.icon or "⚡").strip()[:8] or "⚡"
            cur = conn.execute(
                q(
                    "INSERT INTO yokki_servers (name, description, icon, invite_code, owner_id, created_at) VALUES (?, ?, ?, ?, ?, ?)"
                ),
                (name[:80], desc, icon, code, u["id"], now_s),
            )
            sid = cur.lastrowid
            if not sid:
                r = conn.execute(
                    q("SELECT id FROM yokki_servers WHERE invite_code = ? ORDER BY id DESC LIMIT 1"),
                    (code,),
                ).fetchone()
                sid = r["id"]
            conn.execute(
                q("INSERT INTO yokki_server_members (server_id, user_id, role, joined_at) VALUES (?, ?, 'owner', ?)"),
                (sid, u["id"], now_s),
            )
            defaults = [
                ("chung", "text", "Kênh thảo luận chung", 0),
                ("tan-gau", "text", "Chém gió & chia sẻ link", 1),
                ("phong-voice", "voice", "Phòng thoại nhóm", 2),
                ("san-khau", "stage", "Sự kiện thoại / Podcast", 3),
            ]
            for cname, ckind, ctopic, pos in defaults:
                conn.execute(
                    q(
                        "INSERT INTO yokki_server_channels (server_id, name, kind, topic, position, created_at) VALUES (?, ?, ?, ?, ?, ?)"
                    ),
                    (sid, cname, ckind, ctopic, pos, now_s),
                )
            conn.commit()
            row = conn.execute(q("SELECT * FROM yokki_servers WHERE id = ?"), (sid,)).fetchone()
            out = dict(row)
            out["my_role"] = "owner"
            out["member_count"] = 1
            return out
        finally:
            conn.close()

    @router.post("/join")
    def join_server(body: JoinServerBody, u: dict = Depends(get_current_user)):
        code = (body.invite_code or "").strip().upper()
        if not code:
            raise HTTPException(status_code=400, detail="Vui lòng nhập mã mời")
        conn = ensure_ready()
        try:
            srv_row = conn.execute(
                q("SELECT * FROM yokki_servers WHERE UPPER(invite_code) = ?"),
                (code,),
            ).fetchone()
            if not srv_row:
                raise HTTPException(status_code=404, detail="Không tìm thấy server với mã mời này")
            sid = srv_row["id"]
            existing = get_member_role(conn, sid, u["id"])
            if not existing:
                conn.execute(
                    q("INSERT INTO yokki_server_members (server_id, user_id, role, joined_at) VALUES (?, ?, 'member', ?)"),
                    (sid, u["id"], now_iso()),
                )
                conn.commit()
            out = dict(srv_row)
            out["my_role"] = existing or "member"
            return out
        finally:
            conn.close()

    @router.get("/{server_id}/overview")
    def server_overview(server_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            my_role = require_member(conn, server_id, u["id"])
            srv_row = conn.execute(q("SELECT * FROM yokki_servers WHERE id = ?"), (server_id,)).fetchone()
            if not srv_row:
                raise HTTPException(status_code=404, detail="Server không tồn tại")
            channels = conn.execute(
                q("SELECT * FROM yokki_server_channels WHERE server_id = ? ORDER BY position ASC, id ASC"),
                (server_id,),
            ).fetchall()
            threads = conn.execute(
                q(
                    """
                    SELECT t.*, u.username, u.display_name
                    FROM yokki_server_threads t
                    LEFT JOIN users u ON u.id = t.created_by
                    WHERE t.server_id = ?
                    ORDER BY t.id DESC
                    """
                ),
                (server_id,),
            ).fetchall()
            members = conn.execute(
                q(
                    """
                    SELECT m.user_id, m.role, m.joined_at, u.username, u.display_name, u.avatar_url, u.status_text
                    FROM yokki_server_members m
                    JOIN users u ON u.id = m.user_id
                    WHERE m.server_id = ?
                    ORDER BY m.id ASC
                    """
                ),
                (server_id,),
            ).fetchall()
            return {
                "server": dict(srv_row),
                "my_role": my_role,
                "channels": [dict(c) for c in channels],
                "threads": [dict(t) for t in threads],
                "members": [dict(m) for m in members],
            }
        finally:
            conn.close()

    @router.post("/{server_id}/channels")
    def create_channel(server_id: int, body: CreateChannelBody, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            my_role = require_member(conn, server_id, u["id"])
            if ROLE_RANK.get(my_role, 0) < ROLE_RANK["admin"]:
                raise HTTPException(status_code=403, detail="Chỉ Admin hoặc Chủ server mới tạo được kênh")
            cname = _slug_channel(body.name)
            kind = body.kind if body.kind in ALLOWED_KINDS else "text"
            topic = (body.topic or "").strip()[:160]
            pos_row = conn.execute(
                q("SELECT COALESCE(MAX(position), -1) + 1 AS nxt FROM yokki_server_channels WHERE server_id = ?"),
                (server_id,),
            ).fetchone()
            nxt = pos_row["nxt"] if pos_row else 0
            cur = conn.execute(
                q(
                    "INSERT INTO yokki_server_channels (server_id, name, kind, topic, position, created_at) VALUES (?, ?, ?, ?, ?, ?)"
                ),
                (server_id, cname, kind, topic, nxt, now_iso()),
            )
            conn.commit()
            row = conn.execute(
                q("SELECT * FROM yokki_server_channels WHERE id = ?"),
                (cur.lastrowid,),
            ).fetchone()
            return dict(row) if row else {"id": cur.lastrowid, "name": cname, "kind": kind, "topic": topic}
        finally:
            conn.close()

    @router.post("/{server_id}/roles")
    def update_role(server_id: int, body: UpdateRoleBody, u: dict = Depends(get_current_user)):
        role = (body.role or "").strip().lower()
        if role not in ALLOWED_ROLES:
            raise HTTPException(status_code=400, detail="Vai trò không hợp lệ")
        conn = ensure_ready()
        try:
            my_role = require_member(conn, server_id, u["id"])
            if ROLE_RANK.get(my_role, 0) < ROLE_RANK["admin"]:
                raise HTTPException(status_code=403, detail="Không đủ quyền phân vai trò")
            if role == "owner" and my_role != "owner":
                raise HTTPException(status_code=403, detail="Chỉ Chủ server mới gán được quyền owner")
            conn.execute(
                q("UPDATE yokki_server_members SET role = ? WHERE server_id = ? AND user_id = ?"),
                (role, server_id, body.user_id),
            )
            conn.commit()
            return {"ok": True, "user_id": body.user_id, "role": role}
        finally:
            conn.close()

    @router.post("/{server_id}/threads")
    def create_thread(server_id: int, body: CreateThreadBody, u: dict = Depends(get_current_user)):
        title = (body.title or "").strip()
        if len(title) < 2:
            raise HTTPException(status_code=400, detail="Tên luồng thảo luận tối thiểu 2 ký tự")
        conn = ensure_ready()
        try:
            require_member(conn, server_id, u["id"])
            cid = body.channel_id
            if not cid:
                first_ch = conn.execute(
                    q("SELECT id FROM yokki_server_channels WHERE server_id = ? ORDER BY position ASC, id ASC LIMIT 1"),
                    (server_id,),
                ).fetchone()
                if not first_ch:
                    raise HTTPException(status_code=400, detail="Server chưa có kênh nào")
                cid = first_ch["id"]
            now_s = now_iso()
            cur = conn.execute(
                q(
                    "INSERT INTO yokki_server_threads (server_id, channel_id, title, created_by, created_at) VALUES (?, ?, ?, ?, ?)"
                ),
                (server_id, cid, title[:100], u["id"], now_s),
            )
            conn.commit()
            return {
                "id": cur.lastrowid,
                "server_id": server_id,
                "channel_id": cid,
                "title": title[:100],
                "created_by": u["id"],
                "username": u.get("username", ""),
                "display_name": u.get("display_name", u.get("username", "")),
                "created_at": now_s,
            }
        finally:
            conn.close()

    @router.get("/{server_id}/channels/{channel_id}/messages")
    def list_messages(
        server_id: int,
        channel_id: int,
        thread_id: Optional[int] = None,
        u: dict = Depends(get_current_user),
    ):
        conn = ensure_ready()
        try:
            require_member(conn, server_id, u["id"])
            if thread_id is not None:
                rows = conn.execute(
                    q(
                        """
                        SELECT m.*, u.username, u.display_name, u.avatar_url
                        FROM yokki_server_messages m
                        LEFT JOIN users u ON u.id = m.user_id
                        WHERE m.server_id = ? AND m.channel_id = ? AND m.thread_id = ?
                        ORDER BY m.id ASC LIMIT 150
                        """
                    ),
                    (server_id, channel_id, thread_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    q(
                        """
                        SELECT m.*, u.username, u.display_name, u.avatar_url
                        FROM yokki_server_messages m
                        LEFT JOIN users u ON u.id = m.user_id
                        WHERE m.server_id = ? AND m.channel_id = ? AND m.thread_id IS NULL
                        ORDER BY m.id ASC LIMIT 150
                        """
                    ),
                    (server_id, channel_id),
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @router.post("/{server_id}/channels/{channel_id}/messages")
    def send_message(
        server_id: int,
        channel_id: int,
        body: SendServerMessageBody,
        u: dict = Depends(get_current_user),
    ):
        content = (body.content or "").strip()
        if not content:
            raise HTTPException(status_code=400, detail="Nội dung tin nhắn không được trống")
        conn = ensure_ready()
        try:
            require_member(conn, server_id, u["id"])
            now_s = now_iso()
            cur = conn.execute(
                q(
                    """
                    INSERT INTO yokki_server_messages (server_id, channel_id, thread_id, user_id, content, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """
                ),
                (server_id, channel_id, body.thread_id, u["id"], content[:2000], now_s),
            )
            conn.commit()
            return {
                "id": cur.lastrowid,
                "server_id": server_id,
                "channel_id": channel_id,
                "thread_id": body.thread_id,
                "user_id": u["id"],
                "username": u.get("username", ""),
                "display_name": u.get("display_name", u.get("username", "")),
                "avatar_url": u.get("avatar_url", ""),
                "content": content[:2000],
                "created_at": now_s,
            }
        finally:
            conn.close()

    app.include_router(router)
