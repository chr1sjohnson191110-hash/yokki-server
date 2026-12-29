from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel


class CreateGroupBody(BaseModel):
    name: str
    description: str = ""
    privacy: str = "public"  # public | private


class UpdateGroupBody(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    privacy: Optional[str] = None


class CreateGroupPostBody(BaseModel):
    content: str
    file_url: str = ""
    pinned: bool = False


class UpdateGroupPostBody(BaseModel):
    content: Optional[str] = None
    file_url: Optional[str] = None


class GroupCommentBody(BaseModel):
    content: str


class GroupRequestActionBody(BaseModel):
    action: str  # approve | reject


class UpdateEventBody(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    location: Optional[str] = None
    starts_at: Optional[str] = None


class UpdateMarketBody(BaseModel):
    title: Optional[str] = None
    price: Optional[str] = None
    category: Optional[str] = None
    location: Optional[str] = None
    description: Optional[str] = None
    image_url: Optional[str] = None


class MarketStatusBody(BaseModel):
    status: str  # open | sold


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
    image_url: str = ""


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

    def ensure_column(conn, table: str, col: str, ddl: str):
        if use_postgres:
            if hasattr(conn, "_conn"):
                cur = conn._conn.cursor()
                sp = f"sp_col_{table}_{col}"
                try:
                    cur.execute(f"SAVEPOINT {sp}")
                    cur.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} {ddl}")
                    cur.execute(f"RELEASE SAVEPOINT {sp}")
                except Exception:
                    try:
                        cur.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                        cur.execute(f"RELEASE SAVEPOINT {sp}")
                    except Exception:
                        pass
            else:
                try:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} {ddl}")
                except Exception:
                    pass
        else:
            info = conn.execute(f"PRAGMA table_info({table})").fetchall()
            cols = {r["name"] for r in info}
            if col not in cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

    def _insert_id(conn, cur, fallback_sql: str, fallback_params: tuple) -> int:
        lid = getattr(cur, "lastrowid", None)
        if lid:
            return int(lid)
        r = conn.execute(q(fallback_sql), fallback_params).fetchone()
        return int(r["id"]) if r else 0

    def _sanitize_url(raw: str) -> str:
        s = (raw or "").strip()[:400]
        if not s:
            return ""
        low = s.lower()
        if low.startswith("http://") or low.startswith("https://") or (s.startswith("/") and not s.startswith("//")):
            return s
        raise HTTPException(status_code=400, detail="Link đính kèm phải bắt đầu bằng http://, https:// hoặc /")

    def _group_role(conn, group_id: int, owner_id: int, user_id: int) -> str:
        if int(owner_id or 0) == int(user_id):
            return "owner"
        r = conn.execute(
            q("SELECT role FROM yokki_group_members WHERE group_id = ? AND user_id = ? LIMIT 1"),
            (group_id, user_id),
        ).fetchone()
        return r["role"] if r else ""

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
            CREATE TABLE IF NOT EXISTS yokki_group_join_requests (
                id {pk},
                group_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                status TEXT DEFAULT 'pending',
                created_at TEXT NOT NULL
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
                created_at TEXT NOT NULL,
                updated_at TEXT DEFAULT ''
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS yokki_group_post_likes (
                id {pk},
                post_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS yokki_group_post_comments (
                id {pk},
                post_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                content TEXT NOT NULL,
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
                image_url TEXT DEFAULT '',
                status TEXT DEFAULT 'open',
                created_at TEXT NOT NULL,
                updated_at TEXT DEFAULT ''
            )
            """,
        ]
        for st in stmts:
            conn.execute(q(st))
        conn.commit()
        ensure_column(conn, "yokki_group_posts", "updated_at", "TEXT DEFAULT ''")
        ensure_column(conn, "yokki_market_items", "image_url", "TEXT DEFAULT ''")
        ensure_column(conn, "yokki_market_items", "updated_at", "TEXT DEFAULT ''")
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
                           (SELECT COUNT(*) FROM yokki_group_posts p WHERE p.group_id = g.id) AS post_count,
                           EXISTS(SELECT 1 FROM yokki_group_members m2 WHERE m2.group_id = g.id AND m2.user_id = ?) AS is_member,
                           (SELECT m3.role FROM yokki_group_members m3 WHERE m3.group_id = g.id AND m3.user_id = ? LIMIT 1) AS my_role,
                           (SELECT r.status FROM yokki_group_join_requests r WHERE r.group_id = g.id AND r.user_id = ? ORDER BY r.id DESC LIMIT 1) AS join_request_status
                    FROM yokki_groups g
                    ORDER BY g.id DESC
                    """
                ),
                (u["id"], u["id"], u["id"]),
            ).fetchall()
            out = []
            is_app_owner = u.get("role") == "owner"
            for r in rows:
                d = dict(r)
                is_owner = int(d["owner_id"]) == int(u["id"])
                d["is_owner"] = is_owner
                d["is_member"] = bool(d.get("is_member")) or is_owner
                d["my_role"] = "owner" if is_owner else (d.get("my_role") or "")
                if d.get("privacy") == "private" and not d["is_member"] and not is_app_owner:
                    d["post_count"] = 0
                out.append(d)
            return out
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
            gid = _insert_id(
                conn, cur,
                "SELECT id FROM yokki_groups WHERE owner_id = ? AND name = ? ORDER BY id DESC LIMIT 1",
                (u["id"], name[:90]),
            )
            conn.execute(
                q("INSERT INTO yokki_group_members (group_id, user_id, role, joined_at) VALUES (?, ?, 'admin', ?)"),
                (gid, u["id"], now_s),
            )
            conn.commit()
            row = conn.execute(q("SELECT * FROM yokki_groups WHERE id = ?"), (gid,)).fetchone()
            out = dict(row)
            out["member_count"] = 1
            out["post_count"] = 0
            out["is_member"] = True
            out["is_owner"] = True
            out["my_role"] = "owner"
            return out
        finally:
            conn.close()

    @router.post("/groups/{group_id}/update")
    def update_group(group_id: int, body: UpdateGroupBody, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            g = conn.execute(q("SELECT * FROM yokki_groups WHERE id = ?"), (group_id,)).fetchone()
            if not g:
                raise HTTPException(status_code=404, detail="Không tìm thấy hội nhóm")
            role = _group_role(conn, group_id, g["owner_id"], u["id"])
            if role not in ("owner", "admin") and u.get("role") != "owner":
                raise HTTPException(status_code=403, detail="Chỉ Chủ nhóm hoặc Admin mới sửa được nhóm")
            new_name = g["name"] if body.name is None else (body.name or "").strip()[:90]
            if len(new_name) < 2:
                raise HTTPException(status_code=400, detail="Tên hội nhóm tối thiểu 2 ký tự")
            new_desc = g["description"] if body.description is None else (body.description or "").strip()[:240]
            new_priv = g["privacy"] if body.privacy is None else (body.privacy if body.privacy in ("public", "private") else g["privacy"])
            conn.execute(
                q("UPDATE yokki_groups SET name = ?, description = ?, privacy = ? WHERE id = ?"),
                (new_name, new_desc, new_priv, group_id),
            )
            conn.commit()
            updated = conn.execute(q("SELECT * FROM yokki_groups WHERE id = ?"), (group_id,)).fetchone()
            return {"ok": True, "group": dict(updated)}
        finally:
            conn.close()

    @router.delete("/groups/{group_id}")
    def delete_group(group_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            g = conn.execute(q("SELECT * FROM yokki_groups WHERE id = ?"), (group_id,)).fetchone()
            if not g:
                raise HTTPException(status_code=404, detail="Không tìm thấy hội nhóm")
            if int(g["owner_id"]) != int(u["id"]) and u.get("role") != "owner":
                raise HTTPException(status_code=403, detail="Chỉ Chủ nhóm mới xóa được hội nhóm")
            conn.execute(q("DELETE FROM yokki_group_post_likes WHERE post_id IN (SELECT id FROM yokki_group_posts WHERE group_id = ?)"), (group_id,))
            conn.execute(q("DELETE FROM yokki_group_post_comments WHERE post_id IN (SELECT id FROM yokki_group_posts WHERE group_id = ?)"), (group_id,))
            conn.execute(q("DELETE FROM yokki_group_posts WHERE group_id = ?"), (group_id,))
            conn.execute(q("DELETE FROM yokki_group_join_requests WHERE group_id = ?"), (group_id,))
            conn.execute(q("DELETE FROM yokki_group_members WHERE group_id = ?"), (group_id,))
            conn.execute(q("DELETE FROM yokki_groups WHERE id = ?"), (group_id,))
            conn.commit()
            return {"ok": True, "group_id": group_id}
        finally:
            conn.close()

    @router.post("/groups/{group_id}/join")
    def join_group(group_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            g = conn.execute(q("SELECT * FROM yokki_groups WHERE id = ?"), (group_id,)).fetchone()
            if not g:
                raise HTTPException(status_code=404, detail="Không tìm thấy hội nhóm")
            role = _group_role(conn, group_id, g["owner_id"], u["id"])
            if role:
                return {"ok": True, "status": "member", "group_id": group_id}
            if g["privacy"] == "private":
                req = conn.execute(
                    q("SELECT id, status FROM yokki_group_join_requests WHERE group_id = ? AND user_id = ? ORDER BY id DESC LIMIT 1"),
                    (group_id, u["id"]),
                ).fetchone()
                if req and req["status"] == "pending":
                    return {"ok": True, "status": "pending", "group_id": group_id}
                if req:
                    conn.execute(
                        q("UPDATE yokki_group_join_requests SET status = 'pending', created_at = ? WHERE id = ?"),
                        (now_iso(), req["id"]),
                    )
                else:
                    conn.execute(
                        q("INSERT INTO yokki_group_join_requests (group_id, user_id, status, created_at) VALUES (?, ?, 'pending', ?)"),
                        (group_id, u["id"], now_iso()),
                    )
                conn.commit()
                return {"ok": True, "status": "pending", "group_id": group_id}
            conn.execute(
                q("INSERT INTO yokki_group_members (group_id, user_id, role, joined_at) VALUES (?, ?, 'member', ?)"),
                (group_id, u["id"], now_iso()),
            )
            conn.commit()
            return {"ok": True, "status": "member", "group_id": group_id}
        finally:
            conn.close()

    @router.post("/groups/{group_id}/leave")
    def leave_group(group_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            g = conn.execute(q("SELECT * FROM yokki_groups WHERE id = ?"), (group_id,)).fetchone()
            if not g:
                raise HTTPException(status_code=404, detail="Không tìm thấy hội nhóm")
            if int(g["owner_id"]) == int(u["id"]):
                raise HTTPException(status_code=400, detail="Chủ nhóm không thể rời nhóm. Hãy dùng nút Xóa nhóm.")
            conn.execute(
                q("DELETE FROM yokki_group_members WHERE group_id = ? AND user_id = ?"),
                (group_id, u["id"]),
            )
            conn.commit()
            return {"ok": True, "group_id": group_id}
        finally:
            conn.close()

    @router.get("/groups/{group_id}/members")
    def list_group_members(group_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            g = conn.execute(q("SELECT * FROM yokki_groups WHERE id = ?"), (group_id,)).fetchone()
            if not g:
                raise HTTPException(status_code=404, detail="Không tìm thấy hội nhóm")
            my_role = _group_role(conn, group_id, g["owner_id"], u["id"])
            is_app_owner = u.get("role") == "owner"
            if g["privacy"] == "private" and not my_role and not is_app_owner:
                raise HTTPException(status_code=403, detail="Nhóm riêng tư — chỉ thành viên mới xem được danh sách")
            m_rows = conn.execute(
                q(
                    """
                    SELECT m.user_id, m.role, m.joined_at, u.username, u.display_name, u.avatar_url
                    FROM yokki_group_members m
                    JOIN users u ON u.id = m.user_id
                    WHERE m.group_id = ?
                    ORDER BY CASE WHEN m.user_id = ? THEN 0 ELSE 1 END, m.id ASC
                    """
                ),
                (group_id, g["owner_id"]),
            ).fetchall()
            members = []
            for r in m_rows:
                d = dict(r)
                if int(d["user_id"]) == int(g["owner_id"]):
                    d["role"] = "owner"
                members.append(d)
            pending = []
            if my_role in ("owner", "admin") or is_app_owner:
                p_rows = conn.execute(
                    q(
                        """
                        SELECT r.user_id, r.created_at, u.username, u.display_name, u.avatar_url
                        FROM yokki_group_join_requests r
                        JOIN users u ON u.id = r.user_id
                        WHERE r.group_id = ? AND r.status = 'pending'
                        ORDER BY r.id ASC
                        """
                    ),
                    (group_id,),
                ).fetchall()
                pending = [dict(x) for x in p_rows]
            return {"members": members, "pending_requests": pending}
        finally:
            conn.close()

    @router.post("/groups/{group_id}/requests/{req_user_id}")
    def handle_join_request(group_id: int, req_user_id: int, body: GroupRequestActionBody, u: dict = Depends(get_current_user)):
        action = (body.action or "").strip().lower()
        if action not in ("approve", "reject"):
            raise HTTPException(status_code=400, detail="Hành động không hợp lệ")
        conn = ensure_ready()
        try:
            g = conn.execute(q("SELECT * FROM yokki_groups WHERE id = ?"), (group_id,)).fetchone()
            if not g:
                raise HTTPException(status_code=404, detail="Không tìm thấy hội nhóm")
            my_role = _group_role(conn, group_id, g["owner_id"], u["id"])
            if my_role not in ("owner", "admin") and u.get("role") != "owner":
                raise HTTPException(status_code=403, detail="Chỉ Chủ nhóm hoặc Admin mới duyệt được yêu cầu")
            pending_req = conn.execute(
                q("SELECT id FROM yokki_group_join_requests WHERE group_id = ? AND user_id = ? AND status = 'pending' ORDER BY id DESC LIMIT 1"),
                (group_id, req_user_id),
            ).fetchone()
            if not pending_req:
                raise HTTPException(status_code=404, detail="Không tìm thấy yêu cầu tham gia đang chờ duyệt")
            if action == "approve":
                conn.execute(
                    q("UPDATE yokki_group_join_requests SET status = 'approved' WHERE group_id = ? AND user_id = ? AND status = 'pending'"),
                    (group_id, req_user_id),
                )
                exists = conn.execute(
                    q("SELECT id FROM yokki_group_members WHERE group_id = ? AND user_id = ?"),
                    (group_id, req_user_id),
                ).fetchone()
                if not exists:
                    conn.execute(
                        q("INSERT INTO yokki_group_members (group_id, user_id, role, joined_at) VALUES (?, ?, 'member', ?)"),
                        (group_id, req_user_id, now_iso()),
                    )
            else:
                conn.execute(
                    q("UPDATE yokki_group_join_requests SET status = 'rejected' WHERE group_id = ? AND user_id = ? AND status = 'pending'"),
                    (group_id, req_user_id),
                )
            conn.commit()
            return {"ok": True, "action": action, "user_id": req_user_id}
        finally:
            conn.close()

    @router.post("/groups/{group_id}/members/{target_user_id}/kick")
    def kick_group_member(group_id: int, target_user_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            g = conn.execute(q("SELECT * FROM yokki_groups WHERE id = ?"), (group_id,)).fetchone()
            if not g:
                raise HTTPException(status_code=404, detail="Không tìm thấy hội nhóm")
            my_role = _group_role(conn, group_id, g["owner_id"], u["id"])
            if my_role not in ("owner", "admin") and u.get("role") != "owner":
                raise HTTPException(status_code=403, detail="Không có quyền mời thành viên ra khỏi nhóm")
            if int(target_user_id) == int(g["owner_id"]):
                raise HTTPException(status_code=403, detail="Không thể kick Chủ nhóm")
            if int(target_user_id) == int(u["id"]):
                raise HTTPException(status_code=400, detail="Không thể tự kick chính mình")
            target_role = _group_role(conn, group_id, g["owner_id"], target_user_id)
            if not target_role:
                raise HTTPException(status_code=404, detail="Thành viên không có trong nhóm")
            if my_role == "admin" and target_role == "admin":
                raise HTTPException(status_code=403, detail="Admin không thể kick Admin khác")
            conn.execute(
                q("DELETE FROM yokki_group_members WHERE group_id = ? AND user_id = ?"),
                (group_id, target_user_id),
            )
            conn.commit()
            return {"ok": True, "user_id": target_user_id}
        finally:
            conn.close()

    @router.get("/groups/{group_id}/posts")
    def list_group_posts(
        group_id: int,
        search: str = Query(default=""),
        pinned_only: bool = Query(default=False),
        u: dict = Depends(get_current_user),
    ):
        conn = ensure_ready()
        try:
            g = conn.execute(q("SELECT * FROM yokki_groups WHERE id = ?"), (group_id,)).fetchone()
            if not g:
                raise HTTPException(status_code=404, detail="Không tìm thấy hội nhóm")
            my_role = _group_role(conn, group_id, g["owner_id"], u["id"])
            if g["privacy"] == "private" and not my_role and u.get("role") != "owner":
                raise HTTPException(status_code=403, detail="Nhóm riêng tư — cần được duyệt tham gia để xem bài viết")
            sql = (
                "SELECT p.*, u.username, u.display_name, u.avatar_url, "
                "CASE WHEN g.owner_id = p.user_id THEN 'owner' "
                "     ELSE COALESCE((SELECT m.role FROM yokki_group_members m WHERE m.group_id = p.group_id AND m.user_id = p.user_id LIMIT 1), '') END AS author_role, "
                "(SELECT COUNT(*) FROM yokki_group_post_likes l WHERE l.post_id = p.id) AS like_count, "
                "EXISTS(SELECT 1 FROM yokki_group_post_likes l2 WHERE l2.post_id = p.id AND l2.user_id = ?) AS liked_by_me, "
                "(SELECT COUNT(*) FROM yokki_group_post_comments c WHERE c.post_id = p.id) AS comment_count "
                "FROM yokki_group_posts p "
                "JOIN yokki_groups g ON g.id = p.group_id "
                "LEFT JOIN users u ON u.id = p.user_id "
                "WHERE p.group_id = ?"
            )
            params: list = [u["id"], group_id]
            if pinned_only:
                sql += " AND p.pinned = 1"
            term = (search or "").strip().lower()
            if term:
                sql += " AND (LOWER(p.content) LIKE ? OR LOWER(p.file_url) LIKE ?)"
                like = f"%{term}%"
                params.extend([like, like])
            sql += " ORDER BY p.pinned DESC, p.id DESC LIMIT 100"
            rows = conn.execute(q(sql), tuple(params)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["liked_by_me"] = bool(d.get("liked_by_me"))
                d["like_count"] = int(d.get("like_count") or 0)
                d["comment_count"] = int(d.get("comment_count") or 0)
                out.append(d)
            return out
        finally:
            conn.close()

    @router.post("/groups/{group_id}/posts")
    def create_group_post(group_id: int, body: CreateGroupPostBody, u: dict = Depends(get_current_user)):
        content = (body.content or "").strip()
        furl = _sanitize_url(body.file_url)
        if not content and not furl:
            raise HTTPException(status_code=400, detail="Cần nhập nội dung hoặc đính kèm link/tài liệu")
        conn = ensure_ready()
        try:
            g = conn.execute(q("SELECT * FROM yokki_groups WHERE id = ?"), (group_id,)).fetchone()
            if not g:
                raise HTTPException(status_code=404, detail="Không tìm thấy hội nhóm")
            my_role = _group_role(conn, group_id, g["owner_id"], u["id"])
            if not my_role:
                raise HTTPException(status_code=403, detail="Bạn cần tham gia nhóm trước khi đăng bài")
            now_s = now_iso()
            can_pin = my_role in ("owner", "admin") or u.get("role") == "owner"
            pin_val = 1 if (body.pinned and can_pin) else 0
            cur = conn.execute(
                q(
                    "INSERT INTO yokki_group_posts (group_id, user_id, content, file_url, pinned, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, '')"
                ),
                (group_id, u["id"], content[:3000], furl, pin_val, now_s),
            )
            conn.commit()
            pid = _insert_id(
                conn, cur,
                "SELECT id FROM yokki_group_posts WHERE group_id = ? AND user_id = ? AND created_at = ? ORDER BY id DESC LIMIT 1",
                (group_id, u["id"], now_s),
            )
            return {
                "id": pid,
                "group_id": group_id,
                "user_id": u["id"],
                "username": u.get("username", ""),
                "display_name": u.get("display_name", u.get("username", "")),
                "avatar_url": u.get("avatar_url", ""),
                "author_role": my_role,
                "content": content[:3000],
                "file_url": furl,
                "pinned": pin_val,
                "like_count": 0,
                "liked_by_me": False,
                "comment_count": 0,
                "created_at": now_s,
                "updated_at": "",
            }
        finally:
            conn.close()

    @router.post("/groups/{group_id}/posts/{post_id}/update")
    def update_group_post(group_id: int, post_id: int, body: UpdateGroupPostBody, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            g = conn.execute(q("SELECT * FROM yokki_groups WHERE id = ?"), (group_id,)).fetchone()
            if not g:
                raise HTTPException(status_code=404, detail="Không tìm thấy hội nhóm")
            post = conn.execute(
                q("SELECT * FROM yokki_group_posts WHERE id = ? AND group_id = ?"),
                (post_id, group_id),
            ).fetchone()
            if not post:
                raise HTTPException(status_code=404, detail="Không tìm thấy bài viết")
            my_role = _group_role(conn, group_id, g["owner_id"], u["id"])
            is_author = int(post["user_id"]) == int(u["id"])
            if not (is_author or my_role in ("owner", "admin") or u.get("role") == "owner"):
                raise HTTPException(status_code=403, detail="Bạn không có quyền sửa bài viết này")
            new_content = post["content"] if body.content is None else (body.content or "").strip()[:3000]
            new_file = post["file_url"] if body.file_url is None else _sanitize_url(body.file_url)
            if not new_content and not new_file:
                raise HTTPException(status_code=400, detail="Cần nhập nội dung hoặc đính kèm link/tài liệu")
            now_s = now_iso()
            conn.execute(
                q("UPDATE yokki_group_posts SET content = ?, file_url = ?, updated_at = ? WHERE id = ?"),
                (new_content, new_file, now_s, post_id),
            )
            conn.commit()
            return {"ok": True, "id": post_id, "content": new_content, "file_url": new_file, "updated_at": now_s}
        finally:
            conn.close()

    @router.post("/groups/{group_id}/posts/{post_id}/pin")
    def toggle_pin_group_post(group_id: int, post_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            g = conn.execute(q("SELECT * FROM yokki_groups WHERE id = ?"), (group_id,)).fetchone()
            if not g:
                raise HTTPException(status_code=404, detail="Không tìm thấy hội nhóm")
            my_role = _group_role(conn, group_id, g["owner_id"], u["id"])
            if my_role not in ("owner", "admin") and u.get("role") != "owner":
                raise HTTPException(status_code=403, detail="Chỉ Chủ nhóm hoặc Admin mới ghim/bỏ ghim được bài viết")
            post = conn.execute(
                q("SELECT id, pinned FROM yokki_group_posts WHERE id = ? AND group_id = ?"),
                (post_id, group_id),
            ).fetchone()
            if not post:
                raise HTTPException(status_code=404, detail="Không tìm thấy bài viết")
            new_pin = 0 if int(post["pinned"] or 0) else 1
            conn.execute(q("UPDATE yokki_group_posts SET pinned = ? WHERE id = ?"), (new_pin, post_id))
            conn.commit()
            return {"ok": True, "id": post_id, "pinned": new_pin}
        finally:
            conn.close()

    @router.delete("/groups/{group_id}/posts/{post_id}")
    def delete_group_post(group_id: int, post_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            g = conn.execute(q("SELECT * FROM yokki_groups WHERE id = ?"), (group_id,)).fetchone()
            if not g:
                raise HTTPException(status_code=404, detail="Không tìm thấy hội nhóm")
            post = conn.execute(
                q("SELECT * FROM yokki_group_posts WHERE id = ? AND group_id = ?"),
                (post_id, group_id),
            ).fetchone()
            if not post:
                raise HTTPException(status_code=404, detail="Không tìm thấy bài viết")
            my_role = _group_role(conn, group_id, g["owner_id"], u["id"])
            is_author = int(post["user_id"]) == int(u["id"])
            if not (is_author or my_role in ("owner", "admin") or u.get("role") == "owner"):
                raise HTTPException(status_code=403, detail="Bạn không có quyền xóa bài viết này")
            conn.execute(q("DELETE FROM yokki_group_post_likes WHERE post_id = ?"), (post_id,))
            conn.execute(q("DELETE FROM yokki_group_post_comments WHERE post_id = ?"), (post_id,))
            conn.execute(q("DELETE FROM yokki_group_posts WHERE id = ?"), (post_id,))
            conn.commit()
            return {"ok": True, "id": post_id}
        finally:
            conn.close()

    @router.post("/groups/{group_id}/posts/{post_id}/like")
    def toggle_like_group_post(group_id: int, post_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            g = conn.execute(q("SELECT * FROM yokki_groups WHERE id = ?"), (group_id,)).fetchone()
            if not g:
                raise HTTPException(status_code=404, detail="Không tìm thấy hội nhóm")
            my_role = _group_role(conn, group_id, g["owner_id"], u["id"])
            if not my_role:
                raise HTTPException(status_code=403, detail="Tham gia nhóm để thích bài viết")
            post = conn.execute(
                q("SELECT id FROM yokki_group_posts WHERE id = ? AND group_id = ?"),
                (post_id, group_id),
            ).fetchone()
            if not post:
                raise HTTPException(status_code=404, detail="Không tìm thấy bài viết")
            existing = conn.execute(
                q("SELECT id FROM yokki_group_post_likes WHERE post_id = ? AND user_id = ?"),
                (post_id, u["id"]),
            ).fetchone()
            if existing:
                conn.execute(q("DELETE FROM yokki_group_post_likes WHERE id = ?"), (existing["id"],))
                liked = False
            else:
                conn.execute(
                    q("INSERT INTO yokki_group_post_likes (post_id, user_id, created_at) VALUES (?, ?, ?)"),
                    (post_id, u["id"], now_iso()),
                )
                liked = True
            conn.commit()
            cnt = conn.execute(
                q("SELECT COUNT(*) AS cnt FROM yokki_group_post_likes WHERE post_id = ?"),
                (post_id,),
            ).fetchone()
            return {"ok": True, "liked": liked, "like_count": int(cnt["cnt"] or 0)}
        finally:
            conn.close()

    @router.get("/groups/{group_id}/posts/{post_id}/comments")
    def list_group_comments(group_id: int, post_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            g = conn.execute(q("SELECT * FROM yokki_groups WHERE id = ?"), (group_id,)).fetchone()
            if not g:
                raise HTTPException(status_code=404, detail="Không tìm thấy hội nhóm")
            my_role = _group_role(conn, group_id, g["owner_id"], u["id"])
            if g["privacy"] == "private" and not my_role and u.get("role") != "owner":
                raise HTTPException(status_code=403, detail="Nhóm riêng tư — cần được duyệt tham gia")
            post = conn.execute(
                q("SELECT id FROM yokki_group_posts WHERE id = ? AND group_id = ?"),
                (post_id, group_id),
            ).fetchone()
            if not post:
                raise HTTPException(status_code=404, detail="Không tìm thấy bài viết")
            rows = conn.execute(
                q(
                    """
                    SELECT c.*, u.username, u.display_name, u.avatar_url
                    FROM yokki_group_post_comments c
                    LEFT JOIN users u ON u.id = c.user_id
                    WHERE c.post_id = ?
                    ORDER BY c.id ASC LIMIT 200
                    """
                ),
                (post_id,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @router.post("/groups/{group_id}/posts/{post_id}/comments")
    def create_group_comment(group_id: int, post_id: int, body: GroupCommentBody, u: dict = Depends(get_current_user)):
        content = (body.content or "").strip()[:1000]
        if not content:
            raise HTTPException(status_code=400, detail="Nội dung bình luận không được trống")
        conn = ensure_ready()
        try:
            g = conn.execute(q("SELECT * FROM yokki_groups WHERE id = ?"), (group_id,)).fetchone()
            if not g:
                raise HTTPException(status_code=404, detail="Không tìm thấy hội nhóm")
            my_role = _group_role(conn, group_id, g["owner_id"], u["id"])
            if not my_role:
                raise HTTPException(status_code=403, detail="Tham gia nhóm để bình luận")
            post = conn.execute(
                q("SELECT id FROM yokki_group_posts WHERE id = ? AND group_id = ?"),
                (post_id, group_id),
            ).fetchone()
            if not post:
                raise HTTPException(status_code=404, detail="Không tìm thấy bài viết")
            now_s = now_iso()
            cur = conn.execute(
                q("INSERT INTO yokki_group_post_comments (post_id, user_id, content, created_at) VALUES (?, ?, ?, ?)"),
                (post_id, u["id"], content, now_s),
            )
            conn.commit()
            cid = _insert_id(
                conn, cur,
                "SELECT id FROM yokki_group_post_comments WHERE post_id = ? AND user_id = ? AND created_at = ? ORDER BY id DESC LIMIT 1",
                (post_id, u["id"], now_s),
            )
            return {
                "id": cid,
                "post_id": post_id,
                "user_id": u["id"],
                "username": u.get("username", ""),
                "display_name": u.get("display_name", u.get("username", "")),
                "avatar_url": u.get("avatar_url", ""),
                "content": content,
                "created_at": now_s,
            }
        finally:
            conn.close()

    @router.delete("/groups/{group_id}/posts/{post_id}/comments/{comment_id}")
    def delete_group_comment(group_id: int, post_id: int, comment_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            g = conn.execute(q("SELECT * FROM yokki_groups WHERE id = ?"), (group_id,)).fetchone()
            if not g:
                raise HTTPException(status_code=404, detail="Không tìm thấy hội nhóm")
            cm = conn.execute(
                q(
                    """
                    SELECT c.* FROM yokki_group_post_comments c
                    JOIN yokki_group_posts p ON p.id = c.post_id
                    WHERE c.id = ? AND c.post_id = ? AND p.group_id = ?
                    """
                ),
                (comment_id, post_id, group_id),
            ).fetchone()
            if not cm:
                raise HTTPException(status_code=404, detail="Không tìm thấy bình luận")
            my_role = _group_role(conn, group_id, g["owner_id"], u["id"])
            if not (int(cm["user_id"]) == int(u["id"]) or my_role in ("owner", "admin") or u.get("role") == "owner"):
                raise HTTPException(status_code=403, detail="Không có quyền xóa bình luận này")
            conn.execute(q("DELETE FROM yokki_group_post_comments WHERE id = ?"), (comment_id,))
            conn.commit()
            return {"ok": True, "id": comment_id}
        finally:
            conn.close()

    # --- SU KIEN (EVENTS) ---
    @router.get("/events")
    def list_events(
        search: str = Query(default=""),
        filter_mode: str = Query(default="all", alias="filter"),
        u: dict = Depends(get_current_user),
    ):
        conn = ensure_ready()
        try:
            sql = (
                "SELECT e.*, u.display_name AS creator_name, u.username AS creator_username, u.avatar_url AS creator_avatar_url, "
                "(SELECT COUNT(*) FROM yokki_event_rsvps r WHERE r.event_id = e.id AND r.status = 'going') AS going_count, "
                "EXISTS(SELECT 1 FROM yokki_event_rsvps r2 WHERE r2.event_id = e.id AND r2.user_id = ? AND r2.status = 'going') AS is_going "
                "FROM yokki_events e "
                "LEFT JOIN users u ON u.id = e.creator_id "
                "WHERE 1=1"
            )
            params: list = [u["id"]]
            fmode = (filter_mode or "all").strip().lower()
            if fmode == "going":
                sql += " AND EXISTS(SELECT 1 FROM yokki_event_rsvps rg WHERE rg.event_id = e.id AND rg.user_id = ? AND rg.status = 'going')"
                params.append(u["id"])
            elif fmode == "mine":
                sql += " AND e.creator_id = ?"
                params.append(u["id"])
            term = (search or "").strip().lower()
            if term:
                like = f"%{term}%"
                sql += " AND (LOWER(e.title) LIKE ? OR LOWER(e.description) LIKE ? OR LOWER(e.location) LIKE ?)"
                params.extend([like, like, like])
            sql += " ORDER BY e.id DESC LIMIT 120"
            rows = conn.execute(q(sql), tuple(params)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["is_going"] = bool(d.get("is_going"))
                d["going_count"] = int(d.get("going_count") or 0)
                out.append(d)
            return out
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
            eid = _insert_id(
                conn,
                cur,
                "SELECT id FROM yokki_events WHERE creator_id = ? AND title = ? AND created_at = ? ORDER BY id DESC LIMIT 1",
                (u["id"], title[:120], now_s),
            )
            if eid:
                conn.execute(
                    q("INSERT INTO yokki_event_rsvps (event_id, user_id, status, updated_at) VALUES (?, ?, 'going', ?)"),
                    (eid, u["id"], now_s),
                )
            conn.commit()
            return {"ok": True, "id": eid, "title": title[:120]}
        finally:
            conn.close()

    @router.post("/events/{event_id}/update")
    def update_event(event_id: int, body: UpdateEventBody, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            ev = conn.execute(q("SELECT * FROM yokki_events WHERE id = ?"), (event_id,)).fetchone()
            if not ev:
                raise HTTPException(status_code=404, detail="Không tìm thấy sự kiện")
            if int(ev["creator_id"]) != int(u["id"]) and u.get("role") != "owner":
                raise HTTPException(status_code=403, detail="Chỉ người tạo sự kiện mới được sửa")
            new_title = ev["title"] if body.title is None else (body.title or "").strip()[:120]
            if len(new_title) < 2:
                raise HTTPException(status_code=400, detail="Tên sự kiện tối thiểu 2 ký tự")
            new_desc = ev["description"] if body.description is None else (body.description or "").strip()[:500]
            new_loc = ev["location"] if body.location is None else (body.location or "").strip()[:160]
            new_starts = ev["starts_at"] if body.starts_at is None else (body.starts_at or "").strip()[:80]
            conn.execute(
                q("UPDATE yokki_events SET title = ?, description = ?, location = ?, starts_at = ? WHERE id = ?"),
                (new_title, new_desc, new_loc, new_starts, event_id),
            )
            conn.commit()
            return {"ok": True, "id": event_id}
        finally:
            conn.close()

    @router.delete("/events/{event_id}")
    def delete_event(event_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            ev = conn.execute(q("SELECT * FROM yokki_events WHERE id = ?"), (event_id,)).fetchone()
            if not ev:
                raise HTTPException(status_code=404, detail="Không tìm thấy sự kiện")
            if int(ev["creator_id"]) != int(u["id"]) and u.get("role") != "owner":
                raise HTTPException(status_code=403, detail="Chỉ người tạo sự kiện mới được xóa")
            conn.execute(q("DELETE FROM yokki_event_rsvps WHERE event_id = ?"), (event_id,))
            conn.execute(q("DELETE FROM yokki_events WHERE id = ?"), (event_id,))
            conn.commit()
            return {"ok": True, "id": event_id}
        finally:
            conn.close()

    @router.get("/events/{event_id}/rsvps")
    def list_event_rsvps(event_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            ev = conn.execute(q("SELECT id FROM yokki_events WHERE id = ?"), (event_id,)).fetchone()
            if not ev:
                raise HTTPException(status_code=404, detail="Không tìm thấy sự kiện")
            rows = conn.execute(
                q(
                    """
                    SELECT r.user_id, r.updated_at, u.username, u.display_name, u.avatar_url
                    FROM yokki_event_rsvps r
                    JOIN users u ON u.id = r.user_id
                    WHERE r.event_id = ? AND r.status = 'going'
                    ORDER BY r.id ASC LIMIT 100
                    """
                ),
                (event_id,),
            ).fetchall()
            return [dict(r) for r in rows]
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
            return {"ok": True, "is_going": going, "going_count": int(cnt_row["c"] or 0) if cnt_row else 0}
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
        status_filter: str = Query(default="open", alias="status"),
        u: dict = Depends(get_current_user),
    ):
        conn = ensure_ready()
        try:
            sql = (
                "SELECT m.*, u.username AS seller_username, u.display_name AS seller_name, u.avatar_url AS seller_avatar_url "
                "FROM yokki_market_items m "
                "LEFT JOIN users u ON u.id = m.seller_id "
                "WHERE 1=1"
            )
            params: list = []
            st = (status_filter or "open").strip().lower()
            if st == "mine":
                sql += " AND m.seller_id = ?"
                params.append(u["id"])
            elif st in ("open", "sold"):
                sql += " AND m.status = ?"
                params.append(st)
            if category.strip() and category.strip() != "Tất cả":
                sql += " AND m.category = ?"
                params.append(category.strip())
            term = (q_text or "").strip().lower()
            if term:
                sql += " AND (LOWER(m.title) LIKE ? OR LOWER(m.description) LIKE ? OR LOWER(m.location) LIKE ?)"
                like = f"%{term}%"
                params.extend([like, like, like])
            sql += " ORDER BY m.id DESC LIMIT 120"
            rows = conn.execute(q(sql), tuple(params)).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @router.post("/market")
    def create_market_item(body: CreateMarketBody, u: dict = Depends(get_current_user)):
        title = (body.title or "").strip()
        if len(title) < 2:
            raise HTTPException(status_code=400, detail="Tiêu đề tin đăng tối thiểu 2 ký tự")
        img_url = _sanitize_url(getattr(body, "image_url", "") or "")
        conn = ensure_ready()
        try:
            now_s = now_iso()
            cur = conn.execute(
                q(
                    """
                    INSERT INTO yokki_market_items (seller_id, title, price, category, location, description, image_url, status, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?, '')
                    """
                ),
                (
                    u["id"],
                    title[:120],
                    (body.price or "Thỏa thuận").strip()[:60],
                    (body.category or "Đồ cũ").strip()[:40],
                    (body.location or "").strip()[:120],
                    (body.description or "").strip()[:800],
                    img_url,
                    now_s,
                ),
            )
            conn.commit()
            mid = _insert_id(
                conn,
                cur,
                "SELECT id FROM yokki_market_items WHERE seller_id = ? AND title = ? AND created_at = ? ORDER BY id DESC LIMIT 1",
                (u["id"], title[:120], now_s),
            )
            return {"ok": True, "id": mid, "title": title[:120]}
        finally:
            conn.close()

    @router.post("/market/{item_id}/update")
    def update_market_item(item_id: int, body: UpdateMarketBody, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            it = conn.execute(q("SELECT * FROM yokki_market_items WHERE id = ?"), (item_id,)).fetchone()
            if not it:
                raise HTTPException(status_code=404, detail="Không tìm thấy tin đăng")
            if int(it["seller_id"]) != int(u["id"]) and u.get("role") != "owner":
                raise HTTPException(status_code=403, detail="Chỉ người đăng tin mới được sửa")
            new_title = it["title"] if body.title is None else (body.title or "").strip()[:120]
            if len(new_title) < 2:
                raise HTTPException(status_code=400, detail="Tiêu đề tin đăng tối thiểu 2 ký tự")
            new_price = it["price"] if body.price is None else ((body.price or "").strip()[:60] or "Thỏa thuận")
            new_cat = it["category"] if body.category is None else ((body.category or "").strip()[:40] or "Đồ cũ")
            new_loc = it["location"] if body.location is None else (body.location or "").strip()[:120]
            new_desc = it["description"] if body.description is None else (body.description or "").strip()[:800]
            cur_img = it["image_url"] if "image_url" in it.keys() else ""
            new_img = cur_img if body.image_url is None else _sanitize_url(body.image_url)
            conn.execute(
                q(
                    """
                    UPDATE yokki_market_items
                    SET title = ?, price = ?, category = ?, location = ?, description = ?, image_url = ?, updated_at = ?
                    WHERE id = ?
                    """
                ),
                (new_title, new_price, new_cat, new_loc, new_desc, new_img, now_iso(), item_id),
            )
            conn.commit()
            return {"ok": True, "id": item_id}
        finally:
            conn.close()

    @router.post("/market/{item_id}/status")
    def update_market_status(item_id: int, body: MarketStatusBody, u: dict = Depends(get_current_user)):
        new_st = (body.status or "").strip().lower()
        if new_st not in ("open", "sold"):
            raise HTTPException(status_code=400, detail="Trạng thái không hợp lệ")
        conn = ensure_ready()
        try:
            it = conn.execute(q("SELECT * FROM yokki_market_items WHERE id = ?"), (item_id,)).fetchone()
            if not it:
                raise HTTPException(status_code=404, detail="Không tìm thấy tin đăng")
            if int(it["seller_id"]) != int(u["id"]) and u.get("role") != "owner":
                raise HTTPException(status_code=403, detail="Chỉ người đăng tin mới đổi được trạng thái")
            conn.execute(
                q("UPDATE yokki_market_items SET status = ?, updated_at = ? WHERE id = ?"),
                (new_st, now_iso(), item_id),
            )
            conn.commit()
            return {"ok": True, "id": item_id, "status": new_st}
        finally:
            conn.close()

    @router.delete("/market/{item_id}")
    def delete_market_item(item_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            it = conn.execute(q("SELECT * FROM yokki_market_items WHERE id = ?"), (item_id,)).fetchone()
            if not it:
                raise HTTPException(status_code=404, detail="Không tìm thấy tin đăng")
            if int(it["seller_id"]) != int(u["id"]) and u.get("role") != "owner":
                raise HTTPException(status_code=403, detail="Chỉ người đăng tin mới được xóa")
            conn.execute(q("DELETE FROM yokki_market_items WHERE id = ?"), (item_id,))
            conn.commit()
            return {"ok": True, "id": item_id}
        finally:
            conn.close()

    app.include_router(router)
