import re
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel


class CreateLiveBody(BaseModel):
    title: str
    category: str = "Giải trí"


class UpdateLiveBody(BaseModel):
    title: Optional[str] = None
    category: Optional[str] = None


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


class UpdateProductBody(BaseModel):
    title: Optional[str] = None
    price: Optional[int] = None
    stock: Optional[int] = None


class BuyProductBody(BaseModel):
    qty: int = 1
    receiver_name: str
    phone: str
    address: str
    note: str = ""
    payment_method: str = "cod"  # cod | bank_transfer


class UpdateOrderStatusBody(BaseModel):
    status: str  # confirmed | shipping | completed | cancelled


class CreateRemixBody(BaseModel):
    mode: str = "duet"  # duet | stitch | playlist
    source_label: str = ""
    caption: str = ""
    playlist_name: str = ""


ALLOWED_PAYMENT_METHODS = {"cod", "bank_transfer"}
SELLER_TRANSITIONS = {
    "pending": {"confirmed", "cancelled"},
    "confirmed": {"shipping", "cancelled"},
    "shipping": {"completed", "cancelled"},
}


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
                created_at TEXT NOT NULL,
                ended_at TEXT DEFAULT ''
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
                is_active INTEGER DEFAULT 1,
                created_at TEXT NOT NULL
            )
            """,
            f"""
            CREATE TABLE IF NOT EXISTS yokki_shop_orders (
                id {pk},
                product_id INTEGER NOT NULL,
                seller_id INTEGER DEFAULT 0,
                buyer_id INTEGER NOT NULL,
                product_title TEXT DEFAULT '',
                qty INTEGER DEFAULT 1,
                unit_price INTEGER DEFAULT 0,
                total_price INTEGER DEFAULT 0,
                receiver_name TEXT DEFAULT '',
                phone TEXT DEFAULT '',
                address TEXT DEFAULT '',
                note TEXT DEFAULT '',
                payment_method TEXT DEFAULT 'cod',
                status TEXT DEFAULT 'pending',
                created_at TEXT NOT NULL,
                updated_at TEXT DEFAULT ''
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

        ensure_column(conn, "yokki_live_rooms", "ended_at", "TEXT DEFAULT ''")
        ensure_column(conn, "yokki_shop_products", "is_active", "INTEGER DEFAULT 1")
        ensure_column(conn, "yokki_shop_orders", "seller_id", "INTEGER DEFAULT 0")
        ensure_column(conn, "yokki_shop_orders", "product_title", "TEXT DEFAULT ''")
        ensure_column(conn, "yokki_shop_orders", "unit_price", "INTEGER DEFAULT 0")
        ensure_column(conn, "yokki_shop_orders", "receiver_name", "TEXT DEFAULT ''")
        ensure_column(conn, "yokki_shop_orders", "phone", "TEXT DEFAULT ''")
        ensure_column(conn, "yokki_shop_orders", "address", "TEXT DEFAULT ''")
        ensure_column(conn, "yokki_shop_orders", "note", "TEXT DEFAULT ''")
        ensure_column(conn, "yokki_shop_orders", "payment_method", "TEXT DEFAULT 'cod'")
        ensure_column(conn, "yokki_shop_orders", "status", "TEXT DEFAULT 'pending'")
        ensure_column(conn, "yokki_shop_orders", "updated_at", "TEXT DEFAULT ''")
        conn.commit()

    def ensure_ready():
        conn = get_db()
        try:
            init_tables(conn)
            return conn
        except Exception:
            conn.close()
            raise

    def _is_owner_or(u: dict, target_user_id: int) -> bool:
        return int(u["id"]) == int(target_user_id or 0) or u.get("role") == "owner"

    # --- LIVE & PK ---
    @router.get("/lives")
    def list_lives(include_ended: bool = Query(default=False), u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            if include_ended:
                rows = conn.execute(
                    q(
                        """
                        SELECT l.*, u.username AS host_username, u.display_name AS host_name
                        FROM yokki_live_rooms l
                        LEFT JOIN users u ON u.id = l.host_id
                        ORDER BY CASE WHEN l.status = 'live' THEN 0 ELSE 1 END, l.id DESC
                        LIMIT 40
                        """
                    )
                ).fetchall()
            else:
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
                    "INSERT INTO yokki_live_rooms (host_id, title, category, status, created_at, ended_at) VALUES (?, ?, ?, 'live', ?, '')"
                ),
                (u["id"], title[:120], (body.category or "Giải trí").strip()[:40], now_s),
            )
            conn.commit()
            lid = cur.lastrowid
            if not lid:
                r_lid = conn.execute(
                    q("SELECT id FROM yokki_live_rooms WHERE host_id = ? AND created_at = ? ORDER BY id DESC LIMIT 1"),
                    (u["id"], now_s),
                ).fetchone()
                lid = r_lid["id"] if r_lid else 0
            row = conn.execute(q("SELECT * FROM yokki_live_rooms WHERE id = ?"), (lid,)).fetchone()
            return dict(row) if row else {"id": lid, "title": title[:120], "status": "live"}
        finally:
            conn.close()

    @router.post("/lives/{live_id}/update")
    def update_live(live_id: int, body: UpdateLiveBody, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            room = conn.execute(q("SELECT * FROM yokki_live_rooms WHERE id = ?"), (live_id,)).fetchone()
            if not room:
                raise HTTPException(status_code=404, detail="Không tìm thấy phòng live")
            if not _is_owner_or(u, room["host_id"]):
                raise HTTPException(status_code=403, detail="Chỉ chủ phòng hoặc Owner mới sửa được thông tin live")
            if room["status"] != "live":
                raise HTTPException(status_code=400, detail="Phòng live đã kết thúc")
            new_title = room["title"] if body.title is None else (body.title or "").strip()[:120]
            if len(new_title) < 2:
                raise HTTPException(status_code=400, detail="Tiêu đề livestream tối thiểu 2 ký tự")
            new_cat = room["category"] if body.category is None else ((body.category or "").strip()[:40] or "Giải trí")
            conn.execute(
                q("UPDATE yokki_live_rooms SET title = ?, category = ? WHERE id = ?"),
                (new_title, new_cat, live_id),
            )
            conn.commit()
            updated = conn.execute(q("SELECT * FROM yokki_live_rooms WHERE id = ?"), (live_id,)).fetchone()
            return {"ok": True, "room": dict(updated)}
        finally:
            conn.close()

    @router.get("/lives/{live_id}/gifts")
    def list_live_gifts(live_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            room = conn.execute(q("SELECT id FROM yokki_live_rooms WHERE id = ?"), (live_id,)).fetchone()
            if not room:
                raise HTTPException(status_code=404, detail="Không tìm thấy phòng live")
            rows = conn.execute(
                q(
                    """
                    SELECT g.*, u.username AS sender_username, u.display_name AS sender_name
                    FROM yokki_live_gifts g
                    LEFT JOIN users u ON u.id = g.sender_id
                    WHERE g.live_id = ?
                    ORDER BY g.id DESC LIMIT 30
                    """
                ),
                (live_id,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    @router.post("/lives/{live_id}/end")
    def end_live(live_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            room = conn.execute(q("SELECT * FROM yokki_live_rooms WHERE id = ?"), (live_id,)).fetchone()
            if not room:
                raise HTTPException(status_code=404, detail="Không tìm thấy phòng live")
            if not _is_owner_or(u, room["host_id"]):
                raise HTTPException(status_code=403, detail="Chỉ chủ phòng hoặc Owner mới tắt được livestream")
            if room["status"] != "ended":
                conn.execute(
                    q("UPDATE yokki_live_rooms SET status = 'ended', pk_active = 0, ended_at = ? WHERE id = ?"),
                    (now_iso(), live_id),
                )
                conn.commit()
            updated = conn.execute(q("SELECT * FROM yokki_live_rooms WHERE id = ?"), (live_id,)).fetchone()
            return {"ok": True, "room": dict(updated)}
        finally:
            conn.close()

    @router.post("/lives/{live_id}/pk")
    def start_pk(live_id: int, body: StartPkBody, u: dict = Depends(get_current_user)):
        cname = (body.challenger_name or "").strip()
        if len(cname) < 2:
            raise HTTPException(status_code=400, detail="Nhập tên đối thủ đấu PK (tối thiểu 2 ký tự)")
        conn = ensure_ready()
        try:
            room = conn.execute(q("SELECT * FROM yokki_live_rooms WHERE id = ?"), (live_id,)).fetchone()
            if not room:
                raise HTTPException(status_code=404, detail="Không tìm thấy phòng live")
            if room["status"] != "live":
                raise HTTPException(status_code=400, detail="Phòng live đã kết thúc")
            if not _is_owner_or(u, room["host_id"]):
                raise HTTPException(status_code=403, detail="Chỉ chủ phòng hoặc Owner mới mở được trận PK")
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

    @router.post("/lives/{live_id}/pk/end")
    def end_pk(live_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            room = conn.execute(q("SELECT * FROM yokki_live_rooms WHERE id = ?"), (live_id,)).fetchone()
            if not room:
                raise HTTPException(status_code=404, detail="Không tìm thấy phòng live")
            if not _is_owner_or(u, room["host_id"]):
                raise HTTPException(status_code=403, detail="Chỉ chủ phòng hoặc Owner mới kết thúc được PK")
            hs = int(room["host_score"] or 0)
            cs = int(room["challenger_score"] or 0)
            winner = "host" if hs > cs else ("challenger" if cs > hs else "draw")
            conn.execute(q("UPDATE yokki_live_rooms SET pk_active = 0 WHERE id = ?"), (live_id,))
            conn.commit()
            updated = conn.execute(q("SELECT * FROM yokki_live_rooms WHERE id = ?"), (live_id,)).fetchone()
            return {"ok": True, "winner": winner, "room": dict(updated)}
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
            if room["status"] != "live":
                raise HTTPException(status_code=400, detail="Phòng live đã kết thúc, không thể tặng quà")
            if side == "challenger" and not int(room["pk_active"] or 0):
                raise HTTPException(status_code=400, detail="Chưa có trận PK đang diễn ra")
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

    # --- SHOP PRODUCTS & CHECKOUT ORDERS ---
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
                    WHERE COALESCE(p.is_active, 1) = 1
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
        price = max(0, min(int(body.price or 0), 1000000000))
        stock = max(0, min(int(body.stock or 1), 99999))
        conn = ensure_ready()
        try:
            now_s = now_iso()
            cur = conn.execute(
                q(
                    "INSERT INTO yokki_shop_products (seller_id, live_id, title, price, stock, is_active, created_at) VALUES (?, ?, ?, ?, ?, 1, ?)"
                ),
                (u["id"], int(body.live_id or 0), title[:120], price, stock, now_s),
            )
            conn.commit()
            pid = cur.lastrowid
            if not pid:
                r_pid = conn.execute(
                    q("SELECT id FROM yokki_shop_products WHERE seller_id = ? AND created_at = ? ORDER BY id DESC LIMIT 1"),
                    (u["id"], now_s),
                ).fetchone()
                pid = r_pid["id"] if r_pid else 0
            return {"ok": True, "id": pid, "title": title[:120]}
        finally:
            conn.close()

    @router.post("/products/{product_id}/update")
    def update_product(product_id: int, body: UpdateProductBody, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            prod = conn.execute(
                q("SELECT * FROM yokki_shop_products WHERE id = ? AND COALESCE(is_active, 1) = 1"),
                (product_id,),
            ).fetchone()
            if not prod:
                raise HTTPException(status_code=404, detail="Không tìm thấy sản phẩm")
            if not _is_owner_or(u, prod["seller_id"]):
                raise HTTPException(status_code=403, detail="Chỉ người bán hoặc Owner mới sửa được sản phẩm")
            new_title = prod["title"] if body.title is None else (body.title or "").strip()[:120]
            if len(new_title) < 2:
                raise HTTPException(status_code=400, detail="Tên sản phẩm tối thiểu 2 ký tự")
            new_price = int(prod["price"] or 0) if body.price is None else max(0, min(int(body.price), 1000000000))
            new_stock = int(prod["stock"] or 0) if body.stock is None else max(0, min(int(body.stock), 99999))
            conn.execute(
                q("UPDATE yokki_shop_products SET title = ?, price = ?, stock = ? WHERE id = ?"),
                (new_title, new_price, new_stock, product_id),
            )
            conn.commit()
            updated = conn.execute(q("SELECT * FROM yokki_shop_products WHERE id = ?"), (product_id,)).fetchone()
            return {"ok": True, "product": dict(updated)}
        finally:
            conn.close()

    @router.delete("/products/{product_id}")
    def delete_product(product_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            prod = conn.execute(
                q("SELECT * FROM yokki_shop_products WHERE id = ? AND COALESCE(is_active, 1) = 1"),
                (product_id,),
            ).fetchone()
            if not prod:
                raise HTTPException(status_code=404, detail="Không tìm thấy sản phẩm")
            if not _is_owner_or(u, prod["seller_id"]):
                raise HTTPException(status_code=403, detail="Chỉ người bán hoặc Owner mới xóa được sản phẩm")
            conn.execute(q("UPDATE yokki_shop_products SET is_active = 0 WHERE id = ?"), (product_id,))
            conn.commit()
            return {"ok": True, "id": product_id}
        finally:
            conn.close()

    @router.post("/products/{product_id}/buy")
    def buy_product(product_id: int, body: BuyProductBody, u: dict = Depends(get_current_user)):
        qty = max(1, min(int(body.qty or 1), 99))
        r_name = (body.receiver_name or "").strip()[:100]
        r_phone = (body.phone or "").strip()[:30]
        phone_digits = re.sub(r"\D", "", r_phone)
        r_addr = (body.address or "").strip()[:300]
        r_note = (body.note or "").strip()[:300]
        pm = (body.payment_method or "cod").strip().lower()
        if pm not in ALLOWED_PAYMENT_METHODS:
            raise HTTPException(status_code=400, detail="Phương thức thanh toán không hợp lệ")
        if len(r_name) < 2:
            raise HTTPException(status_code=400, detail="Vui lòng nhập họ tên người nhận")
        if len(phone_digits) < 8 or len(phone_digits) > 15:
            raise HTTPException(status_code=400, detail="Số điện thoại không hợp lệ (8-15 chữ số)")
        if len(r_addr) < 5:
            raise HTTPException(status_code=400, detail="Vui lòng nhập địa chỉ giao hàng đầy đủ")

        conn = ensure_ready()
        try:
            prod = conn.execute(
                q("SELECT * FROM yokki_shop_products WHERE id = ? AND COALESCE(is_active, 1) = 1"),
                (product_id,),
            ).fetchone()
            if not prod:
                raise HTTPException(status_code=404, detail="Sản phẩm không còn mở bán")
            if int(prod["seller_id"] or 0) == int(u["id"]):
                raise HTTPException(status_code=400, detail="Bạn không thể tự đặt mua sản phẩm của chính mình")
            if int(prod["stock"] or 0) < qty:
                raise HTTPException(status_code=400, detail=f"Tồn kho chỉ còn {int(prod['stock'] or 0)} sản phẩm")

            cur_upd = conn.execute(
                q("UPDATE yokki_shop_products SET stock = stock - ? WHERE id = ? AND COALESCE(is_active, 1) = 1 AND stock >= ?"),
                (qty, product_id, qty),
            )
            rc = getattr(cur_upd, "rowcount", None)
            if rc is not None and rc == 0:
                conn.rollback()
                raise HTTPException(status_code=400, detail="Sản phẩm vừa hết hàng hoặc không đủ số lượng")

            unit_price = int(prod["price"] or 0)
            total = unit_price * qty
            now_s = now_iso()
            cur_ins = conn.execute(
                q(
                    """
                    INSERT INTO yokki_shop_orders
                        (product_id, seller_id, buyer_id, product_title, qty, unit_price, total_price,
                         receiver_name, phone, address, note, payment_method, status, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                    """
                ),
                (
                    product_id,
                    int(prod["seller_id"] or 0),
                    u["id"],
                    prod["title"],
                    qty,
                    unit_price,
                    total,
                    r_name,
                    r_phone,
                    r_addr,
                    r_note,
                    pm,
                    now_s,
                    now_s,
                ),
            )
            conn.commit()
            oid = cur_ins.lastrowid
            if not oid:
                r_oid = conn.execute(
                    q("SELECT id FROM yokki_shop_orders WHERE buyer_id = ? AND product_id = ? AND created_at = ? ORDER BY id DESC LIMIT 1"),
                    (u["id"], product_id, now_s),
                ).fetchone()
                oid = r_oid["id"] if r_oid else 0
            order_row = conn.execute(q("SELECT * FROM yokki_shop_orders WHERE id = ?"), (oid,)).fetchone()
            prod_after = conn.execute(q("SELECT stock FROM yokki_shop_products WHERE id = ?"), (product_id,)).fetchone()
            return {
                "ok": True,
                "order_id": oid,
                "product_id": product_id,
                "stock": int(prod_after["stock"]) if prod_after else 0,
                "total_price": total,
                "status": "pending",
                "payment_method": pm,
                "order": dict(order_row) if order_row else None,
            }
        finally:
            conn.close()

    @router.get("/orders")
    def list_orders(u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            base_sql = """
                SELECT o.*,
                       p.title AS live_prod_title,
                       p.seller_id AS prod_seller_id,
                       bu.username AS buyer_username, bu.display_name AS buyer_name,
                       su.username AS seller_username, su.display_name AS seller_name
                FROM yokki_shop_orders o
                LEFT JOIN yokki_shop_products p ON p.id = o.product_id
                LEFT JOIN users bu ON bu.id = o.buyer_id
                LEFT JOIN users su ON su.id = COALESCE(NULLIF(o.seller_id, 0), p.seller_id)
            """
            buying_rows = conn.execute(
                q(base_sql + " WHERE o.buyer_id = ? ORDER BY o.id DESC LIMIT 60"),
                (u["id"],),
            ).fetchall()
            selling_rows = conn.execute(
                q(base_sql + " WHERE COALESCE(NULLIF(o.seller_id, 0), p.seller_id) = ? ORDER BY o.id DESC LIMIT 60"),
                (u["id"],),
            ).fetchall()

            def fmt(r):
                d = dict(r)
                d["product_title"] = d.get("product_title") or d.get("live_prod_title") or f"Sản phẩm #{d.get('product_id')}"
                d["status"] = d.get("status") or "pending"
                d["payment_method"] = d.get("payment_method") or "cod"
                d["seller_id"] = int(d.get("seller_id") or d.get("prod_seller_id") or 0)
                d["unit_price"] = int(d.get("unit_price") or (int(d.get("total_price") or 0) // max(1, int(d.get("qty") or 1))))
                return d

            return {
                "buying": [fmt(r) for r in buying_rows],
                "selling": [fmt(r) for r in selling_rows],
            }
        finally:
            conn.close()

    @router.post("/orders/{order_id}/status")
    def update_order_status(order_id: int, body: UpdateOrderStatusBody, u: dict = Depends(get_current_user)):
        target_status = (body.status or "").strip().lower()
        conn = ensure_ready()
        try:
            order = conn.execute(
                q(
                    """
                    SELECT o.*, p.seller_id AS prod_seller_id
                    FROM yokki_shop_orders o
                    LEFT JOIN yokki_shop_products p ON p.id = o.product_id
                    WHERE o.id = ?
                    """
                ),
                (order_id,),
            ).fetchone()
            if not order:
                raise HTTPException(status_code=404, detail="Không tìm thấy đơn hàng")
            seller_id = int(order["seller_id"] or order["prod_seller_id"] or 0)
            is_seller = int(u["id"]) == seller_id or u.get("role") == "owner"
            is_buyer = int(u["id"]) == int(order["buyer_id"] or 0)
            if not is_seller and not is_buyer:
                raise HTTPException(status_code=403, detail="Bạn không có quyền cập nhật đơn hàng này")

            cur_status = (order["status"] or "pending").lower()
            if cur_status in ("completed", "cancelled"):
                raise HTTPException(status_code=400, detail="Đơn hàng đã đóng, không thể đổi trạng thái")

            if is_seller:
                allowed = SELLER_TRANSITIONS.get(cur_status, set())
                if target_status not in allowed:
                    raise HTTPException(status_code=400, detail=f"Không thể chuyển trạng thái từ '{cur_status}' sang '{target_status}'")
            else:
                if cur_status != "pending" or target_status != "cancelled":
                    raise HTTPException(status_code=403, detail="Người mua chỉ có thể hủy đơn khi còn chờ xác nhận")

            conn.execute(
                q("UPDATE yokki_shop_orders SET status = ?, updated_at = ? WHERE id = ?"),
                (target_status, now_iso(), order_id),
            )
            if target_status == "cancelled":
                qty = max(1, int(order["qty"] or 1))
                conn.execute(
                    q("UPDATE yokki_shop_products SET stock = stock + ? WHERE id = ?"),
                    (qty, order["product_id"]),
                )
            conn.commit()
            return {"ok": True, "order_id": order_id, "status": target_status}
        finally:
            conn.close()

    # --- LEGACY REMIX ROUTES (kept for backward compatibility) ---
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
            now_s = now_iso()
            cur = conn.execute(
                q(
                    "INSERT INTO yokki_video_remixes (user_id, mode, source_label, caption, playlist_name, created_at) VALUES (?, ?, ?, ?, ?, ?)"
                ),
                (u["id"], mode, (body.source_label or "").strip()[:120], cap[:400], plist, now_s),
            )
            conn.commit()
            rid = cur.lastrowid
            if not rid:
                r_rid = conn.execute(
                    q("SELECT id FROM yokki_video_remixes WHERE user_id = ? AND created_at = ? ORDER BY id DESC LIMIT 1"),
                    (u["id"], now_s),
                ).fetchone()
                rid = r_rid["id"] if r_rid else 0
            return {"ok": True, "id": rid, "mode": mode}
        finally:
            conn.close()

    @router.delete("/remixes/{remix_id}")
    def delete_remix(remix_id: int, u: dict = Depends(get_current_user)):
        conn = ensure_ready()
        try:
            row = conn.execute(q("SELECT * FROM yokki_video_remixes WHERE id = ?"), (remix_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Không tìm thấy remix")
            if not _is_owner_or(u, row["user_id"]):
                raise HTTPException(status_code=403, detail="Chỉ người tạo hoặc Owner mới xóa được")
            conn.execute(q("DELETE FROM yokki_video_remixes WHERE id = ?"), (remix_id,))
            conn.commit()
            return {"ok": True, "id": remix_id}
        finally:
            conn.close()

    app.include_router(router)
