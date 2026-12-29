from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel


class CreatePageBody(BaseModel):
    name: str
    category: str = "Thương hiệu"
    description: str = ""
    ad_budget: int = 0


class ActivityBody(BaseModel):
    activity_type: str = "gaming"  # gaming | music | watching
    activity_title: str = ""
    area: str = ""
    dating_opt_in: bool = False


def register_yokki_social_plus(app, get_db, get_current_user, now_iso, use_postgres: bool = False):
    router = APIRouter(prefix="/api/ext/plus", tags=["yokki-social-plus"])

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
            CREATE TABLE IF NOT EXISTS yokki_fanpages (
                id {pk},
                owner_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                category TEXT DEFAULT 'Thương hiệu',
                description TEXT DEFAULT '',
                ad_budget INTEGER DEFAULT 0,
                followers_count INTEGER DEFAULT 1,
                created_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS yokki_user_activities (
                user_id INTEGER PRIMARY KEY,
                activity_type TEXT DEFAULT 'gaming',
                activity_title TEXT DEFAULT '',
                area TEXT DEFAULT '',
                dating_opt_in INTEGER DEFAULT 0,
                updated_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS yokki_dating_likes (
                id {pk},
                from_user_id INTEGER NOT NULL,
                to_user_id INTEGER NOT NULL,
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

    # --- FANPAGE & QUANG CAO ---
    @router.get("/pages")
    def list_pages(u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            rows = conn.execute(
                q(
                    """
                    SELECT p.*, u.username AS owner_username, u.display_name AS owner_name
                    FROM yokki_fanpages p
                    LEFT JOIN users u ON u.id = p.owner_id
                    ORDER BY p.id DESC LIMIT 50
                    """
                )
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @router.post("/pages")
    def create_page(body: CreatePageBody, u: dict = Depends(get_current_user)):
        name = (body.name or "").strip()
        if len(name) < 2:
            raise HTTPException(status_code=400, detail="Tên Trang tối thiểu 2 ký tự")
        budget = max(0, int(body.ad_budget or 0))
        conn = ensure_ready()
        try:
            cur = conn.execute(
                q(
                    "INSERT INTO yokki_fanpages (owner_id, name, category, description, ad_budget, followers_count, created_at) VALUES (?, ?, ?, ?, ?, 1, ?)"
                ),
                (u["id"], name[:100], (body.category or "Thương hiệu").strip()[:50], (body.description or "").strip()[:300], budget, now_iso()),
            )
            conn.commit()
            return {"ok": True, "id": cur.lastrowid, "name": name[:100]}
        finally:
            conn.close()

    @router.post("/pages/{page_id}/follow")
    def follow_page(page_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            p = conn.execute(q("SELECT id, followers_count FROM yokki_fanpages WHERE id = ?"), (page_id,)).fetchone()
            if not p:
                raise HTTPException(status_code=404, detail="Không tìm thấy Trang")
            nxt = int(p["followers_count"] or 0) + 1
            conn.execute(q("UPDATE yokki_fanpages SET followers_count = ? WHERE id = ?"), (nxt, page_id))
            conn.commit()
            return {"ok": True, "followers_count": nxt}
        finally:
            conn.close()

    # --- TRANG THAI HOAT DONG & TIM QUANH DAY / HEN HO ---
    @router.post("/activity")
    def save_activity(body: ActivityBody, u: dict = Depends(get_current_user)):
        atype = body.activity_type if body.activity_type in ("gaming", "music", "watching") else "gaming"
        conn = ensure_ready()
        try:
            now_s = now_iso()
            dating_val = 1 if body.dating_opt_in else 0
            title = (body.activity_title or "").strip()[:120]
            area = (body.area or "").strip()[:80]
            existing = conn.execute(q("SELECT user_id FROM yokki_user_activities WHERE user_id = ?"), (u["id"],)).fetchone()
            if existing:
                conn.execute(
                    q(
                        "UPDATE yokki_user_activities SET activity_type = ?, activity_title = ?, area = ?, dating_opt_in = ?, updated_at = ? WHERE user_id = ?"
                    ),
                    (atype, title, area, dating_val, now_s, u["id"]),
                )
            else:
                conn.execute(
                    q(
                        "INSERT INTO yokki_user_activities (user_id, activity_type, activity_title, area, dating_opt_in, updated_at) VALUES (?, ?, ?, ?, ?, ?)"
                    ),
                    (u["id"], atype, title, area, dating_val, now_s),
                )
            conn.commit()
            return {"ok": True}
        finally:
            conn.close()

    @router.get("/nearby")
    def list_nearby(dating_only: bool = False, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            blocked_rows = conn.execute(
                q("SELECT blocker_id, blocked_id FROM user_blocks WHERE blocker_id = ? OR blocked_id = ?"),
                (u["id"], u["id"]),
            ).fetchall()
            blocked_ids = {b["blocked_id"] if b["blocker_id"] == u["id"] else b["blocker_id"] for b in blocked_rows}

            rows = conn.execute(
                q(
                    """
                    SELECT usr.id, usr.username, usr.display_name, usr.avatar_url, usr.bio, usr.is_private,
                           act.activity_type, act.activity_title, act.area, act.dating_opt_in
                    FROM users usr
                    LEFT JOIN yokki_user_activities act ON act.user_id = usr.id
                    WHERE usr.id != ?
                    ORDER BY usr.id DESC LIMIT 40
                    """
                ),
                (u["id"],),
            ).fetchall()

            liked_rows = conn.execute(
                q("SELECT to_user_id FROM yokki_dating_likes WHERE from_user_id = ?"),
                (u["id"],),
            ).fetchall()
            liked_set = {r["to_user_id"] for r in liked_rows}

            out = []
            for r in rows:
                if r["id"] in blocked_ids or r["is_private"]:
                    continue
                if dating_only and not r["dating_opt_in"]:
                    continue
                item = dict(r)
                item["is_liked"] = r["id"] in liked_set
                out.append(item)
            return out
        finally:
            conn.close()

    @router.post("/nearby/{target_id}/like")
    def like_nearby(target_id: int, u: dict = Depends(get_current_user)):
        if target_id == u["id"]:
            raise HTTPException(status_code=400, detail="Không thể tự thích chính mình")
        conn = ensure_ready()
        try:
            ex = conn.execute(
                q("SELECT id FROM yokki_dating_likes WHERE from_user_id = ? AND to_user_id = ?"),
                (u["id"], target_id),
            ).fetchone()
            if ex:
                conn.execute(q("DELETE FROM yokki_dating_likes WHERE id = ?"), (ex["id"],))
                liked = False
            else:
                conn.execute(
                    q("INSERT INTO yokki_dating_likes (from_user_id, to_user_id, created_at) VALUES (?, ?, ?)"),
                    (u["id"], target_id, now_iso()),
                )
                liked = True
            conn.commit()
            return {"ok": True, "liked": liked}
        finally:
            conn.close()

    app.include_router(router)
