import random
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel


class CreateBotBody(BaseModel):
    server_id: int
    name: str
    bot_type: str = "music"  # music | moderation | notice | minigame
    banned_words: str = ""
    notice_text: str = ""


class UpdateBotBody(BaseModel):
    name: Optional[str] = None
    bot_type: Optional[str] = None
    banned_words: Optional[str] = None
    notice_text: Optional[str] = None
    enabled: Optional[bool] = None


class RunBotCommandBody(BaseModel):
    command: str  # play | dice | poll | check | notice
    arg: str = ""


ALLOWED_BOT_TYPES = {"music", "moderation", "notice", "minigame"}
ALLOWED_BOT_CMDS = {"play", "dice", "poll", "check", "notice"}
ROLE_RANK = {"member": 1, "mod": 2, "admin": 3, "owner": 4}


def register_yokki_server_bots(app, get_db, get_current_user, now_iso, use_postgres: bool = False):
    router = APIRouter(prefix="/api/ext/bots", tags=["yokki-server-bots"])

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

    def _insert_id(conn, cur, fallback_sql: str, fallback_params: tuple) -> int:
        lid = getattr(cur, "lastrowid", None)
        if lid:
            return int(lid)
        r = conn.execute(q(fallback_sql), fallback_params).fetchone()
        return int(r["id"]) if r else 0

    def _table_exists(conn, table_name: str) -> bool:
        if use_postgres:
            if hasattr(conn, "_conn"):
                cur = conn._conn.cursor()
                sp = f"sp_tbl_{table_name}"
                try:
                    cur.execute(f"SAVEPOINT {sp}")
                    cur.execute(
                        "SELECT 1 FROM information_schema.tables WHERE table_schema = current_schema() AND table_name = %s LIMIT 1",
                        (table_name,),
                    )
                    ok = cur.fetchone() is not None
                    cur.execute(f"RELEASE SAVEPOINT {sp}")
                    return ok
                except Exception:
                    try:
                        cur.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                        cur.execute(f"RELEASE SAVEPOINT {sp}")
                    except Exception:
                        pass
                    return False
            r = conn.execute(
                "SELECT 1 FROM information_schema.tables WHERE table_schema = current_schema() AND table_name = %s LIMIT 1",
                (table_name,),
            ).fetchone()
            return r is not None
        r = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
            (table_name,),
        ).fetchone()
        return r is not None

    def _require_server_role(conn, server_id: int, u: dict, min_role: str = "member", allow_creator_id: Optional[int] = None) -> str:
        is_app_owner = u.get("role") == "owner"
        if not (_table_exists(conn, "yokki_servers") and _table_exists(conn, "yokki_server_members")):
            raise HTTPException(status_code=404, detail="Server không tồn tại")
        srv = conn.execute(q("SELECT id FROM yokki_servers WHERE id = ?"), (server_id,)).fetchone()
        if not srv:
            raise HTTPException(status_code=404, detail="Server không tồn tại")
        mem = conn.execute(
            q("SELECT role FROM yokki_server_members WHERE server_id = ? AND user_id = ?"),
            (server_id, u["id"]),
        ).fetchone()
        my_role = mem["role"] if mem else ""
        if is_app_owner:
            return my_role or "owner"
        if not my_role:
            raise HTTPException(status_code=403, detail="Bạn chưa tham gia server này")
        if ROLE_RANK.get(my_role, 0) >= ROLE_RANK.get(min_role, 1):
            return my_role
        if allow_creator_id is not None and int(allow_creator_id) == int(u["id"]):
            return my_role
        raise HTTPException(status_code=403, detail="Chỉ Admin hoặc Chủ server mới thực hiện được thao tác này")

    def init_tables(conn):
        pk = "SERIAL PRIMARY KEY" if use_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
        conn.execute(
            q(
                f"""
                CREATE TABLE IF NOT EXISTS yokki_server_bots (
                    id {pk},
                    server_id INTEGER NOT NULL,
                    creator_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    bot_type TEXT DEFAULT 'music',
                    banned_words TEXT DEFAULT '',
                    notice_text TEXT DEFAULT '',
                    last_output TEXT DEFAULT '',
                    enabled INTEGER DEFAULT 1,
                    created_at TEXT NOT NULL
                )
                """
            )
        )
        conn.commit()

    def ensure_ready():
        conn = get_db()
        try:
            init_tables(conn)
            return conn
        except Exception:
            conn.close()
            raise

    @router.get("")
    def list_bots(server_id: Optional[int] = None, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            if server_id is not None:
                _require_server_role(conn, int(server_id), u, min_role="member")
                rows = conn.execute(
                    q("SELECT * FROM yokki_server_bots WHERE server_id = ? ORDER BY id DESC"),
                    (int(server_id),),
                ).fetchall()
            else:
                rows = conn.execute(
                    q("SELECT * FROM yokki_server_bots WHERE creator_id = ? ORDER BY id DESC"),
                    (u["id"],),
                ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["enabled"] = bool(1 if d.get("enabled") is None else d.get("enabled"))
                out.append(d)
            return out
        finally:
            conn.close()

    @router.post("")
    def create_bot(body: CreateBotBody, u: dict = Depends(get_current_user)):
        name = (body.name or "").strip()
        if len(name) < 2:
            raise HTTPException(status_code=400, detail="Tên Bot tối thiểu 2 ký tự")
        btype = body.bot_type if body.bot_type in ALLOWED_BOT_TYPES else "music"
        conn = ensure_ready()
        try:
            sid = int(body.server_id)
            _require_server_role(conn, sid, u, min_role="admin")
            now_s = now_iso()
            cur = conn.execute(
                q(
                    """
                    INSERT INTO yokki_server_bots (server_id, creator_id, name, bot_type, banned_words, notice_text, last_output, enabled, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'Sẵn sàng nhận lệnh', 1, ?)
                    """
                ),
                (
                    sid,
                    u["id"],
                    name[:60],
                    btype,
                    (body.banned_words or "").strip()[:300],
                    (body.notice_text or "").strip()[:300],
                    now_s,
                ),
            )
            conn.commit()
            bid = _insert_id(
                conn,
                cur,
                "SELECT id FROM yokki_server_bots WHERE server_id = ? AND creator_id = ? AND name = ? AND created_at = ? ORDER BY id DESC LIMIT 1",
                (sid, u["id"], name[:60], now_s),
            )
            row = conn.execute(q("SELECT * FROM yokki_server_bots WHERE id = ?"), (bid,)).fetchone()
            if row:
                d = dict(row)
                d["enabled"] = bool(1 if d.get("enabled") is None else d.get("enabled"))
                return d
            return {
                "id": bid,
                "server_id": sid,
                "creator_id": u["id"],
                "name": name[:60],
                "bot_type": btype,
                "banned_words": (body.banned_words or "").strip()[:300],
                "notice_text": (body.notice_text or "").strip()[:300],
                "last_output": "Sẵn sàng nhận lệnh",
                "enabled": True,
                "created_at": now_s,
            }
        finally:
            conn.close()

    @router.post("/{bot_id}/update")
    def update_bot(bot_id: int, body: UpdateBotBody, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            bot = conn.execute(q("SELECT * FROM yokki_server_bots WHERE id = ?"), (bot_id,)).fetchone()
            if not bot:
                raise HTTPException(status_code=404, detail="Không tìm thấy Bot")
            _require_server_role(conn, int(bot["server_id"]), u, min_role="admin", allow_creator_id=int(bot["creator_id"]))
            new_name = bot["name"] if body.name is None else (body.name or "").strip()[:60]
            if len(new_name) < 2:
                raise HTTPException(status_code=400, detail="Tên Bot tối thiểu 2 ký tự")
            new_type = bot["bot_type"] if body.bot_type is None else (body.bot_type if body.bot_type in ALLOWED_BOT_TYPES else bot["bot_type"])
            new_banned = bot["banned_words"] if body.banned_words is None else (body.banned_words or "").strip()[:300]
            new_notice = bot["notice_text"] if body.notice_text is None else (body.notice_text or "").strip()[:300]
            cur_en = 1 if bot["enabled"] is None else int(bot["enabled"])
            new_en = cur_en if body.enabled is None else (1 if body.enabled else 0)
            conn.execute(
                q(
                    """
                    UPDATE yokki_server_bots
                    SET name = ?, bot_type = ?, banned_words = ?, notice_text = ?, enabled = ?
                    WHERE id = ?
                    """
                ),
                (new_name, new_type, new_banned, new_notice, new_en, bot_id),
            )
            conn.commit()
            updated = conn.execute(q("SELECT * FROM yokki_server_bots WHERE id = ?"), (bot_id,)).fetchone()
            d = dict(updated)
            d["enabled"] = bool(1 if d.get("enabled") is None else d.get("enabled"))
            return {"ok": True, "bot": d}
        finally:
            conn.close()

    @router.delete("/{bot_id}")
    def delete_bot(bot_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            bot = conn.execute(q("SELECT * FROM yokki_server_bots WHERE id = ?"), (bot_id,)).fetchone()
            if not bot:
                raise HTTPException(status_code=404, detail="Không tìm thấy Bot")
            _require_server_role(conn, int(bot["server_id"]), u, min_role="admin", allow_creator_id=int(bot["creator_id"]))
            conn.execute(q("DELETE FROM yokki_server_bots WHERE id = ?"), (bot_id,))
            conn.commit()
            return {"ok": True, "bot_id": bot_id}
        finally:
            conn.close()

    @router.post("/{bot_id}/run")
    def run_bot_command(bot_id: int, body: RunBotCommandBody, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            bot = conn.execute(q("SELECT * FROM yokki_server_bots WHERE id = ?"), (bot_id,)).fetchone()
            if not bot:
                raise HTTPException(status_code=404, detail="Không tìm thấy Bot")
            _require_server_role(conn, int(bot["server_id"]), u, min_role="member")
            if not int(1 if bot["enabled"] is None else bot["enabled"]):
                raise HTTPException(status_code=400, detail="Bot đang tạm tắt. Admin có thể bật lại để sử dụng.")
            cmd = (body.command or "check").strip().lower()
            if cmd not in ALLOWED_BOT_CMDS:
                raise HTTPException(status_code=400, detail="Lệnh Bot không hợp lệ")
            arg = (body.arg or "").strip()
            if cmd == "play":
                out = f"🎵 Đang xếp hàng phát nhạc/âm thanh: {arg or 'Lo-fi Chill Mix'}"
            elif cmd == "dice":
                out = f"🎲 Mini-game xúc xắc: {u.get('display_name') or u.get('username') or 'Bạn'} tung được {random.randint(1, 6)} điểm!"
            elif cmd == "poll":
                out = f"📊 Đã mở thăm dò nhanh: {arg or 'Hôm nay chơi gì?'}"
            elif cmd == "notice":
                msg = arg or (bot["notice_text"] or "").strip() or "Chưa có nội dung thông báo mặc định."
                out = f"📢 Thông báo: {msg}"
            else:
                words = [w.strip() for w in (bot["banned_words"] or "").split(",") if w.strip()]
                flagged = [w for w in words if arg and w.lower() in arg.lower()]
                if flagged:
                    out = f"🛡️ Kiểm duyệt phát hiện từ cấm: {', '.join(flagged)} -> Đã cảnh báo/lọc nội dung."
                else:
                    out = f"🛡️ Kiểm duyệt sạch ({len(words)} từ cấm) · Thông báo: {bot['notice_text'] or 'Hoạt động bình thường'}"
            conn.execute(q("UPDATE yokki_server_bots SET last_output = ? WHERE id = ?"), (out[:300], bot_id))
            conn.commit()
            return {"ok": True, "output": out[:300]}
        finally:
            conn.close()

    app.include_router(router)
