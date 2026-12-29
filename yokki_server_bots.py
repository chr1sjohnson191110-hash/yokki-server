from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel


class CreateBotBody(BaseModel):
    server_id: int
    name: str
    bot_type: str = "music"  # music | moderation | notice | minigame
    banned_words: str = ""
    notice_text: str = ""


class RunBotCommandBody(BaseModel):
    command: str  # play | dice | poll | check
    arg: str = ""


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

    def init_tables(conn):
        pk = "SERIAL PRIMARY KEY" if use_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
        stmts = [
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

    @router.get("")
    def list_bots(server_id: Optional[int] = None, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            if server_id is not None:
                rows = conn.execute(
                    q("SELECT * FROM yokki_server_bots WHERE server_id = ? ORDER BY id DESC"),
                    (server_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    q("SELECT * FROM yokki_server_bots WHERE creator_id = ? ORDER BY id DESC"),
                    (u["id"],),
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @router.post("")
    def create_bot(body: CreateBotBody, u: dict = Depends(get_current_user)):
        name = (body.name or "").strip()
        if len(name) < 2:
            raise HTTPException(status_code=400, detail="Tên Bot tối thiểu 2 ký tự")
        btype = body.bot_type if body.bot_type in ("music", "moderation", "notice", "minigame") else "music"
        conn = ensure_ready()
        try:
            cur = conn.execute(
                q(
                    """
                    INSERT INTO yokki_server_bots (server_id, creator_id, name, bot_type, banned_words, notice_text, last_output, enabled, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'Sẵn sàng nhận lệnh', 1, ?)
                    """
                ),
                (
                    int(body.server_id),
                    u["id"],
                    name[:60],
                    btype,
                    (body.banned_words or "").strip()[:300],
                    (body.notice_text or "").strip()[:300],
                    now_iso(),
                ),
            )
            conn.commit()
            row = conn.execute(q("SELECT * FROM yokki_server_bots WHERE id = ?"), (cur.lastrowid,)).fetchone()
            return dict(row) if row else {"id": cur.lastrowid, "name": name[:60]}
        finally:
            conn.close()

    @router.post("/{bot_id}/run")
    def run_bot_command(bot_id: int, body: RunBotCommandBody, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            bot = conn.execute(q("SELECT * FROM yokki_server_bots WHERE id = ?"), (bot_id,)).fetchone()
            if not bot:
                raise HTTPException(status_code=404, detail="Không tìm thấy Bot")
            cmd = (body.command or "check").strip().lower()
            arg = (body.arg or "").strip()
            if cmd == "play":
                out = f"🎵 Đang xếp hàng phát nhạc/âm thanh: {arg or 'Lo-fi Chill Mix'}"
            elif cmd == "dice":
                import random
                out = f"🎲 Mini-game xúc xắc: {u.get('display_name') or 'Bạn'} tung được {random.randint(1, 6)} điểm!"
            elif cmd == "poll":
                out = f"📊 Đã mở thăm dò nhanh: {arg or 'Hôm nay chơi gì?'}"
            else:
                words = [w.strip() for w in (bot["banned_words"] or "").split(",") if w.strip()]
                flagged = [w for w in words if w.lower() in arg.lower()]
                if flagged:
                    out = f"🛡️ Kiểm duyệt phát hiện từ cấm: {', '.join(flagged)} -> Đã cảnh báo/lọc nội dung."
                else:
                    out = f"🛡️ Kiểm duyệt sạch ({len(words)} từ cấm) · Thông báo: {bot['notice_text'] or 'Hoạt động bình thường'}"
            conn.execute(q("UPDATE yokki_server_bots SET last_output = ? WHERE id = ?"), (out[:300], bot_id))
            conn.commit()
            return {"ok": True, "output": out}
        finally:
            conn.close()

    app.include_router(router)
