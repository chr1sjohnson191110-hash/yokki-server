from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel


class CreateLiveBody(BaseModel):
    title: str
    category: str = "Giải trí"


class GiftBody(BaseModel):
    gift_name: str = "Tim Lửa"
    coins: int = 10
    side: str = "host"  # host | challenger


class StartPkBody(BaseModel):
    challenger_name: str


class CreateProductBody(BaseModel):
    title: str
    price: int = 99000
    stock: int = 10
    live_id: int = 0


class CreateRemixBody(BaseModel):
    mode: str = "duet"  # duet | stitch | playlist
    source_label: str = ""
    caption: str = ""
    playlist_name: str = ""


def register_yokki_live_studio(app, get_db, get_current_user, now_iso, use_postgres: bool = False):
    router = APIRouter(prefix="/api/ext/studio", tags=["yokki-live-studio"])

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
            CREATE TABLE IF NOT EXISTS yokki_live_rooms (
                id {pk},
                host_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                category TEXT DEFAULT 'Giải trí',
                status TEXT DEFAULT 'live',
                pk_active INTEGER DEFAULT 0,
                challenger_name TEXT DEFAULT '',
                host_score INTEGER DEFAULT 0,
                challenger_score INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS yokki_live_gifts (
                id {pk},
                live_id INTEGER NOT NULL,
                sender_id INTEGER NOT NULL,
                gift_name TEXT NOT NULL,
                coins INTEGER DEFAULT 10,
                side TEXT DEFAULT 'host',
                created_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS yokki_shop_products (
                id {pk},
                seller_id INTEGER NOT NULL,
                live_id INTEGER DEFAULT 0,
                title TEXT NOT NULL,
                price INTEGER DEFAULT 99000,
                stock INTEGER DEFAULT 10,
                created_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS yokki_shop_orders (
                id {pk},
                product_id INTEGER NOT NULL,
                buyer_id INTEGER NOT NULL,
                qty INTEGER DEFAULT 1,
                total_price INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS yokki_video_remixes (
                id {pk},
                user_id INTEGER NOT NULL,
                mode TEXT DEFAULT 'duet',
                source_label TEXT DEFAULT '',
                caption TEXT DEFAULT '',
                playlist_name TEXT DEFAULT '',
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

    @router.get("/lives")
    def list_lives(u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            rows = conn.execute(
                q(
                    """
                    SELECT l.*, u.username AS host_username, u.display_name AS host_name
                    FROM yokki_live_rooms l
                    LEFT JOIN users u ON u.id = l.host_id
                    WHERE l.status = 'live'
                    ORDER BY l.id DESC LIMIT 30
                    """
                )
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @router.post("/lives")
    def create_live(body: CreateLiveBody, u: dict = Depends(get_current_user)):
        title = (body.title or "").strip()
        if len(title) < 2:
            raise HTTPException(status_code=400, detail="Tiêu đề livestream tối thiểu 2 ký tự")
        conn = ensure_ready()
        try:
            now_s = now_iso()
            cur = conn.execute(
                q(
                    "INSERT INTO yokki_live_rooms (host_id, title, category, status, created_at) VALUES (?, ?, ?, 'live', ?)"
                ),
                (u["id"], title[:120], (body.category or "Giải trí").strip()[:40], now_s),
            )
            conn.commit()
            row = conn.execute(q("SELECT * FROM yokki_live_rooms WHERE id = ?"), (cur.lastrowid,)).fetchone()
            return dict(row) if row else {"id": cur.lastrowid, "title": title[:120]}
        finally:
            conn.close()

    @router.post("/lives/{live_id}/pk")
    def start_pk(live_id: int, body: StartPkBody, u: dict = Depends(get_current_user)):
        cname = (body.challenger_name or "").strip()
        if len(cname) < 2:
            raise HTTPException(status_code=400, detail="Nhập tên đối thủ đấu PK")
        conn = ensure_ready()
        try:
            room = conn.execute(q("SELECT * FROM yokki_live_rooms WHERE id = ?"), (live_id,)).fetchone()
            if not room:
                raise HTTPException(status_code=404, detail="Không tìm thấy phòng live")
            conn.execute(
                q(
                    "UPDATE yokki_live_rooms SET pk_active = 1, challenger_name = ?, host_score = COALESCE(host_score, 0), challenger_score = COALESCE(challenger_score, 0) WHERE id = ?"
                ),
                (cname[:80], live_id),
            )
            conn.commit()
            updated = conn.execute(q("SELECT * FROM yokki_live_rooms WHERE id = ?"), (live_id,)).fetchone()
            return dict(updated)
        finally:
            conn.close()

    @router.post("/lives/{live_id}/gift")
    def send_gift(live_id: int, body: GiftBody, u: dict = Depends(get_current_user)):
        coins = max(1, min(int(body.coins or 10), 100000))
        side = "challenger" if body.side == "challenger" else "host"
        gname = (body.gift_name or "Tim Lửa").strip()[:40] or "Tim Lửa"
        conn = ensure_ready()
        try:
            room = conn.execute(q("SELECT * FROM yokki_live_rooms WHERE id = ?"), (live_id,)).fetchone()
            if not room:
                raise HTTPException(status_code=404, detail="Không tìm thấy phòng live")
            now_s = now_iso()
            conn.execute(
                q(
                    "INSERT INTO yokki_live_gifts (live_id, sender_id, gift_name, coins, side, created_at) VALUES (?, ?, ?, ?, ?, ?)"
                ),
                (live_id, u["id"], gname, coins, side, now_s),
            )
            if side == "challenger":
                conn.execute(
                    q("UPDATE yokki_live_rooms SET challenger_score = COALESCE(challenger_score, 0) + ? WHERE id = ?"),
                    (coins, live_id),
                )
            else:
                conn.execute(
                    q("UPDATE yokki_live_rooms SET host_score = COALESCE(host_score, 0) + ? WHERE id = ?"),
                    (coins, live_id),
                )
            conn.commit()
            updated = conn.execute(q("SELECT * FROM yokki_live_rooms WHERE id = ?"), (live_id,)).fetchone()
            return {
                "ok": True,
                "gift_name": gname,
                "coins": coins,
                "side": side,
                "sender_name": u.get("display_name") or u.get("username") or "Member",
                "room": dict(updated),
            }
        finally:
            conn.close()

    @router.get("/products")
    def list_products(u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            rows = conn.execute(
                q(
                    """
                    SELECT p.*, u.username AS seller_username, u.display_name AS seller_name
                    FROM yokki_shop_products p
                    LEFT JOIN users u ON u.id = p.seller_id
                    ORDER BY p.id DESC LIMIT 60
                    """
                )
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @router.post("/products")
    def create_product(body: CreateProductBody, u: dict = Depends(get_current_user)):
        title = (body.title or "").strip()
        if len(title) < 2:
            raise HTTPException(status_code=400, detail="Tên sản phẩm tối thiểu 2 ký tự")
        price = max(0, int(body.price or 0))
        stock = max(1, min(int(body.stock or 1), 9999))
        conn = ensure_ready()
        try:
            cur = conn.execute(
                q(
                    "INSERT INTO yokki_shop_products (seller_id, live_id, title, price, stock, created_at) VALUES (?, ?, ?, ?, ?, ?)"
                ),
                (u["id"], int(body.live_id or 0), title[:120], price, stock, now_iso()),
            )
            conn.commit()
            return {"ok": True, "id": cur.lastrowid, "title": title[:120]}
        finally:
            conn.close()

    @router.post("/products/{product_id}/buy")
    def buy_product(product_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            prod = conn.execute(q("SELECT * FROM yokki_shop_products WHERE id = ?"), (product_id,)).fetchone()
            if not prod:
                raise HTTPException(status_code=404, detail="Không tìm thấy sản phẩm")
            if int(prod["stock"] or 0) <= 0:
                raise HTTPException(status_code=400, detail="Sản phẩm đã hết hàng")
            new_stock = int(prod["stock"]) - 1
            total = int(prod["price"] or 0)
            conn.execute(q("UPDATE yokki_shop_products SET stock = ? WHERE id = ?"), (new_stock, product_id))
            conn.execute(
                q(
                    "INSERT INTO yokki_shop_orders (product_id, buyer_id, qty, total_price, created_at) VALUES (?, ?, 1, ?, ?)"
                ),
                (product_id, u["id"], total, now_iso()),
            )
            conn.commit()
            return {"ok": True, "product_id": product_id, "stock": new_stock, "total_price": total}
        finally:
            conn.close()

    @router.get("/remixes")
    def list_remixes(u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            rows = conn.execute(
                q(
                    """
                    SELECT r.*, u.username, u.display_name
                    FROM yokki_video_remixes r
                    LEFT JOIN users u ON u.id = r.user_id
                    ORDER BY r.id DESC LIMIT 60
                    """
                )
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @router.post("/remixes")
    def create_remix(body: CreateRemixBody, u: dict = Depends(get_current_user)):
        mode = body.mode if body.mode in ("duet", "stitch", "playlist") else "duet"
        cap = (body.caption or "").strip()
        if not cap and mode != "playlist":
            raise HTTPException(status_code=400, detail="Nhập nội dung hoặc tên video")
        plist = (body.playlist_name or ("Danh sách yêu thích" if mode == "playlist" else "")).strip()[:80]
        conn = ensure_ready()
        try:
            cur = conn.execute(
                q(
                    "INSERT INTO yokki_video_remixes (user_id, mode, source_label, caption, playlist_name, created_at) VALUES (?, ?, ?, ?, ?, ?)"
                ),
                (u["id"], mode, (body.source_label or "").strip()[:120], cap[:400], plist, now_iso()),
            )
            conn.commit()
            return {"ok": True, "id": cur.lastrowid, "mode": mode}
        finally:
            conn.close()

    app.include_router(router)
