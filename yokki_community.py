from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel


class CreateGroupBody(BaseModel):
    name: str
    description: str = ""
    privacy: str = "public"  # public | private


class CreateGroupPostBody(BaseModel):
    content: str
    file_url: str = ""
    pinned: bool = False


class CreateEventBody(BaseModel):
    title: str
    description: str = ""
    location: str = ""
    starts_at: str = ""


class CreateMarketBody(BaseModel):
    title: str
    price: str = "Thỏa thuận"
    category: str = "Đồ cũ"
    location: str = ""
    description: str = ""


def register_yokki_community(app, get_db, get_current_user, now_iso, use_postgres: bool = False):
    router = APIRouter(prefix="/api/ext/community", tags=["yokki-community"])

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
            CREATE TABLE IF NOT EXISTS yokki_groups (
                id {pk},
                name TEXT NOT NULL,
                description TEXT DEFAULT '',
                privacy TEXT DEFAULT 'public',
                owner_id INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS yokki_group_members (
                id {pk},
                group_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                role TEXT DEFAULT 'member',
                joined_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS yokki_group_posts (
                id {pk},
                group_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                content TEXT NOT NULL,
                file_url TEXT DEFAULT '',
                pinned INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS yokki_events (
                id {pk},
                title TEXT NOT NULL,
                description TEXT DEFAULT '',
                location TEXT DEFAULT '',
                starts_at TEXT DEFAULT '',
                creator_id INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS yokki_event_rsvps (
                id {pk},
                event_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                status TEXT DEFAULT 'going',
                updated_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS yokki_market_items (
                id {pk},
                seller_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                price TEXT DEFAULT 'Thỏa thuận',
                category TEXT DEFAULT 'Đồ cũ',
                location TEXT DEFAULT '',
                description TEXT DEFAULT '',
                status TEXT DEFAULT 'open',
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

    # --- HOI NHOM (GROUPS) ---
    @router.get("/groups")
    def list_groups(u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            rows = conn.execute(
                q(
                    """
                    SELECT g.*,
                           (SELECT COUNT(*) FROM yokki_group_members m WHERE m.group_id = g.id) AS member_count,
                           EXISTS(SELECT 1 FROM yokki_group_members m2 WHERE m2.group_id = g.id AND m2.user_id = ?) AS is_member
                    FROM yokki_groups g
                    ORDER BY g.id DESC
                    """
                ),
                (u["id"],),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @router.post("/groups")
    def create_group(body: CreateGroupBody, u: dict = Depends(get_current_user)):
        name = (body.name or "").strip()
        if len(name) < 2:
            raise HTTPException(status_code=400, detail="Tên hội nhóm tối thiểu 2 ký tự")
        priv = body.privacy if body.privacy in ("public", "private") else "public"
        conn = ensure_ready()
        try:
            now_s = now_iso()
            cur = conn.execute(
                q("INSERT INTO yokki_groups (name, description, privacy, owner_id, created_at) VALUES (?, ?, ?, ?, ?)"),
                (name[:90], (body.description or "").strip()[:240], priv, u["id"], now_s),
            )
            gid = cur.lastrowid
            if not gid:
                r = conn.execute(
                    q("SELECT id FROM yokki_groups WHERE owner_id = ? AND name = ? ORDER BY id DESC LIMIT 1"),
                    (u["id"], name[:90]),
                ).fetchone()
                gid = r["id"]
            conn.execute(
                q("INSERT INTO yokki_group_members (group_id, user_id, role, joined_at) VALUES (?, ?, 'admin', ?)"),
                (gid, u["id"], now_s),
            )
            conn.commit()
            row = conn.execute(q("SELECT * FROM yokki_groups WHERE id = ?"), (gid,)).fetchone()
            out = dict(row)
            out["member_count"] = 1
            out["is_member"] = True
            return out
        finally:
            conn.close()

    @router.post("/groups/{group_id}/join")
    def join_group(group_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            g = conn.execute(q("SELECT id FROM yokki_groups WHERE id = ?"), (group_id,)).fetchone()
            if not g:
                raise HTTPException(status_code=404, detail="Không tìm thấy hội nhóm")
            m = conn.execute(
                q("SELECT id FROM yokki_group_members WHERE group_id = ? AND user_id = ?"),
                (group_id, u["id"]),
            ).fetchone()
            if not m:
                conn.execute(
                    q("INSERT INTO yokki_group_members (group_id, user_id, role, joined_at) VALUES (?, ?, 'member', ?)"),
                    (group_id, u["id"], now_iso()),
                )
                conn.commit()
            return {"ok": True, "group_id": group_id}
        finally:
            conn.close()

    @router.get("/groups/{group_id}/posts")
    def list_group_posts(
        group_id: int,
        search: str = Query(default=""),
        u: dict = Depends(get_current_user),
    ):
        conn = ensure_ready()
        try:
            sql = (
                "SELECT p.*, u.username, u.display_name, u.avatar_url "
                "FROM yokki_group_posts p "
                "LEFT JOIN users u ON u.id = p.user_id "
                "WHERE p.group_id = ?"
            )
            params: list = [group_id]
            term = (search or "").strip().lower()
            if term:
                sql += " AND (LOWER(p.content) LIKE ? OR LOWER(p.file_url) LIKE ?)"
                like = f"%{term}%"
                params.extend([like, like])
            sql += " ORDER BY p.pinned DESC, p.id DESC LIMIT 100"
            rows = conn.execute(q(sql), tuple(params)).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @router.post("/groups/{group_id}/posts")
    def create_group_post(group_id: int, body: CreateGroupPostBody, u: dict = Depends(get_current_user)):
        content = (body.content or "").strip()
        furl = (body.file_url or "").strip()[:300]
        if not content and not furl:
            raise HTTPException(status_code=400, detail="Cần nhập nội dung hoặc đính kèm file")
        conn = ensure_ready()
        try:
            g = conn.execute(q("SELECT id FROM yokki_groups WHERE id = ?"), (group_id,)).fetchone()
            if not g:
                raise HTTPException(status_code=404, detail="Không tìm thấy hội nhóm")
            now_s = now_iso()
            pin_val = 1 if body.pinned else 0
            cur = conn.execute(
                q(
                    "INSERT INTO yokki_group_posts (group_id, user_id, content, file_url, pinned, created_at) VALUES (?, ?, ?, ?, ?, ?)"
                ),
                (group_id, u["id"], content[:3000], furl, pin_val, now_s),
            )
            conn.commit()
            return {
                "id": cur.lastrowid,
                "group_id": group_id,
                "user_id": u["id"],
                "username": u.get("username", ""),
                "display_name": u.get("display_name", u.get("username", "")),
                "avatar_url": u.get("avatar_url", ""),
                "content": content[:3000],
                "file_url": furl,
                "pinned": pin_val,
                "created_at": now_s,
            }
        finally:
            conn.close()

    # --- SU KIEN (EVENTS) ---
    @router.get("/events")
    def list_events(u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            rows = conn.execute(
                q(
                    """
                    SELECT e.*, u.display_name AS creator_name, u.username AS creator_username,
                           (SELECT COUNT(*) FROM yokki_event_rsvps r WHERE r.event_id = e.id AND r.status = 'going') AS going_count,
                           EXISTS(SELECT 1 FROM yokki_event_rsvps r2 WHERE r2.event_id = e.id AND r2.user_id = ? AND r2.status = 'going') AS is_going
                    FROM yokki_events e
                    LEFT JOIN users u ON u.id = e.creator_id
                    ORDER BY e.id DESC
                    """
                ),
                (u["id"],),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @router.post("/events")
    def create_event(body: CreateEventBody, u: dict = Depends(get_current_user)):
        title = (body.title or "").strip()
        if len(title) < 2:
            raise HTTPException(status_code=400, detail="Tên sự kiện tối thiểu 2 ký tự")
        conn = ensure_ready()
        try:
            now_s = now_iso()
            cur = conn.execute(
                q(
                    "INSERT INTO yokki_events (title, description, location, starts_at, creator_id, created_at) VALUES (?, ?, ?, ?, ?, ?)"
                ),
                (
                    title[:120],
                    (body.description or "").strip()[:500],
                    (body.location or "").strip()[:160],
                    (body.starts_at or "").strip()[:80],
                    u["id"],
                    now_s,
                ),
            )
            eid = cur.lastrowid
            if eid:
                conn.execute(
                    q("INSERT INTO yokki_event_rsvps (event_id, user_id, status, updated_at) VALUES (?, ?, 'going', ?)"),
                    (eid, u["id"], now_s),
                )
            conn.commit()
            return {"ok": True, "id": eid, "title": title[:120]}
        finally:
            conn.close()

    @router.post("/events/{event_id}/rsvp")
    def toggle_event_rsvp(event_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            ev = conn.execute(q("SELECT id FROM yokki_events WHERE id = ?"), (event_id,)).fetchone()
            if not ev:
                raise HTTPException(status_code=404, detail="Không tìm thấy sự kiện")
            existing = conn.execute(
                q("SELECT id, status FROM yokki_event_rsvps WHERE event_id = ? AND user_id = ?"),
                (event_id, u["id"]),
            ).fetchone()
            now_s = now_iso()
            if existing and existing["status"] == "going":
                conn.execute(
                    q("UPDATE yokki_event_rsvps SET status = 'declined', updated_at = ? WHERE id = ?"),
                    (now_s, existing["id"]),
                )
                going = False
            elif existing:
                conn.execute(
                    q("UPDATE yokki_event_rsvps SET status = 'going', updated_at = ? WHERE id = ?"),
                    (now_s, existing["id"]),
                )
                going = True
            else:
                conn.execute(
                    q("INSERT INTO yokki_event_rsvps (event_id, user_id, status, updated_at) VALUES (?, ?, 'going', ?)"),
                    (event_id, u["id"], now_s),
                )
                going = True
            conn.commit()
            cnt_row = conn.execute(
                q("SELECT COUNT(*) AS c FROM yokki_event_rsvps WHERE event_id = ? AND status = 'going'"),
                (event_id,),
            ).fetchone()
            return {"ok": True, "is_going": going, "going_count": cnt_row["c"] if cnt_row else 0}
        finally:
            conn.close()

    # --- KY NIEM (MEMORIES) ---
    @router.get("/memories")
    def list_memories(u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            rows = conn.execute(
                q(
                    """
                    SELECT p.id, p.content, p.media_url, p.created_at, u.display_name, u.username
                    FROM posts p
                    LEFT JOIN users u ON u.id = p.user_id
                    WHERE p.user_id = ?
                    ORDER BY p.id DESC LIMIT 20
                    """
                ),
                (u["id"],),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    # --- MARKETPLACE ---
    @router.get("/market")
    def list_market(
        q_text: str = Query(default="", alias="q"),
        category: str = Query(default=""),
        u: dict = Depends(get_current_user),
    ):
        conn = ensure_ready()
        try:
            sql = (
                "SELECT m.*, u.username AS seller_username, u.display_name AS seller_name "
                "FROM yokki_market_items m "
                "LEFT JOIN users u ON u.id = m.seller_id "
                "WHERE m.status = 'open'"
            )
            params: list = []
            if category.strip() and category.strip() != "Tất cả":
                sql += " AND m.category = ?"
                params.append(category.strip())
            term = (q_text or "").strip().lower()
            if term:
                sql += " AND (LOWER(m.title) LIKE ? OR LOWER(m.description) LIKE ? OR LOWER(m.location) LIKE ?)"
                like = f"%{term}%"
                params.extend([like, like, like])
            sql += " ORDER BY m.id DESC LIMIT 100"
            rows = conn.execute(q(sql), tuple(params)).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @router.post("/market")
    def create_market_item(body: CreateMarketBody, u: dict = Depends(get_current_user)):
        title = (body.title or "").strip()
        if len(title) < 2:
            raise HTTPException(status_code=400, detail="Tiêu đề tin đăng tối thiểu 2 ký tự")
        conn = ensure_ready()
        try:
            now_s = now_iso()
            cur = conn.execute(
                q(
                    """
                    INSERT INTO yokki_market_items (seller_id, title, price, category, location, description, status, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'open', ?)
                    """
                ),
                (
                    u["id"],
                    title[:120],
                    (body.price or "Thỏa thuận").strip()[:60],
                    (body.category or "Đồ cũ").strip()[:40],
                    (body.location or "").strip()[:120],
                    (body.description or "").strip()[:800],
                    now_s,
                ),
            )
            conn.commit()
            return {"ok": True, "id": cur.lastrowid, "title": title[:120]}
        finally:
            conn.close()

    app.include_router(router)
