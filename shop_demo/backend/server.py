import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock


PRODUCTS = {
    "cup": {"name": "陶瓷杯", "price": 2900},
    "bag": {"name": "帆布袋", "price": 6900},
    "box": {"name": "收纳盒", "price": 3900},
}
FRONTEND = "http://127.0.0.1:3000"
CART: dict[str, int] = {}
LOCK = Lock()


def cart_snapshot() -> dict:
    items = [{"sku": sku, "quantity": quantity, **PRODUCTS[sku]} for sku, quantity in CART.items()]
    return {
        "items": items,
        "count": sum(item["quantity"] for item in items),
        "total": sum(item["quantity"] * item["price"] for item in items),
    }


class ShopAPI(BaseHTTPRequestHandler):
    def response(self, status: int, data: dict | None = None) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else b""
        self.send_response(status)
        self.send_header("Access-Control-Allow-Origin", FRONTEND)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:
        self.response(204)

    def do_GET(self) -> None:
        match self.path:
            case "/api/health":
                self.response(200, {"status": "ready"})
            case "/api/products":
                self.response(200, {"products": [{"sku": sku, **product} for sku, product in PRODUCTS.items()]})
            case "/api/cart":
                with LOCK:
                    data = cart_snapshot()
                self.response(200, data)
            case _:
                self.response(404, {"error": "接口不存在"})

    def do_POST(self) -> None:
        if self.path == "/api/checkout":
            with LOCK:
                if CART:
                    total = cart_snapshot()["total"]
                    CART.clear()
                    status, data = 200, {"message": "模拟订单已提交", "total": total, "cart": cart_snapshot()}
                else:
                    status, data = 400, {"error": "购物车为空"}
            self.response(status, data)
            return

        if self.path not in {"/api/cart/add", "/api/cart/remove"}:
            self.response(404, {"error": "接口不存在"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 1024:
                raise ValueError
            payload = json.loads(self.rfile.read(size))
            sku = payload.get("sku") if isinstance(payload, dict) else None
            if not isinstance(sku, str) or sku not in PRODUCTS:
                raise ValueError
        except (ValueError, UnicodeError):
            self.response(400, {"error": "商品编号无效"})
            return

        with LOCK:
            if self.path.endswith("/add"):
                CART[sku] = CART.get(sku, 0) + 1
            else:
                CART.pop(sku, None)
            data = cart_snapshot()
        self.response(200, data)


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 8000), ShopAPI).serve_forever()
