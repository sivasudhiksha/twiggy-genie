import os
import json
import uvicorn
from pydantic import BaseModel
from mcp.server.fastmcp import FastMCP, Context
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
import core

from pathlib import Path

WEB = Path(__file__).parent / "web"

class Dish(BaseModel):
    id: str; restaurant_id: str; restaurant: str; name: str; veg_type: str; jain_friendly: bool
    spice_level: int; allergens: list[str]; price: float; prep_minutes: int; rating: float; eta_minutes: int
class Menu(BaseModel):
    restaurant_id: str; name: str; open: bool; dishes: list[Dish]
class Item(BaseModel):
    dish_id: str; name: str; qty: int; price: float; eta_minutes: int
class Cart(BaseModel):
    items: list[Item]; total: float; over_budget: bool; eta_minutes: int
class Preview(Cart):
    address: str; confirmation_id: str | None; message: str
class Order(BaseModel):
    order_id: str; status: str; total: float; address: str; items: list[Item]

mcp = FastMCP("twiggy", stateless_http=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
bearer = lambda req: req.headers.get("authorization", "").removeprefix("Bearer ").strip()
def me(ctx): return core.user_for(bearer(ctx.request_context.request))

@mcp.tool()
def search_restaurants(ctx: Context, query: str = "", cuisine: str = "", veg_only: bool = False,
        max_price: float | None = None, min_rating: float = 0, max_eta: int | None = None,
        min_spice: int = 1, max_spice: int = 5, limit: int = 10) -> list[Dish]:
    """Search dishes at open restaurants. Already filtered for the user's city, diet and allergens. ETA in minutes, price in rupees."""
    return core.search(me(ctx), query, cuisine, veg_only, max_price, min_rating, max_eta, min_spice, max_spice, limit)
@mcp.tool()
def get_menu(ctx: Context, restaurant_id: str) -> Menu:
    """Menu of one restaurant, limited to dishes this user can safely eat."""
    return core.menu(me(ctx), restaurant_id)
@mcp.tool()
def add_to_cart(ctx: Context, dish_id: str, qty: int = 1) -> Cart:
    """Set a dish's quantity in the cart (0 removes it)."""
    return core.add(me(ctx), dish_id, qty)
@mcp.tool()
def view_cart(ctx: Context) -> Cart:
    """Show the cart."""
    return core.cart(me(ctx))
@mcp.tool()
def preview_order(ctx: Context, confirm_high_value: bool = False) -> Preview:
    """Preview the order and get a confirmation_id valid for 10 minutes. Set confirm_high_value only after the user approves an amount above 2000."""
    return core.preview(me(ctx), confirm_high_value)
@mcp.tool()
def place_order(ctx: Context, confirmation_id: str) -> Order:
    """Place the previewed order. Call only after the user explicitly says yes."""
    return core.place(me(ctx), confirmation_id)
@mcp.tool()
def track_order(ctx: Context, order_id: str) -> Order:
    """Current order status."""
    return core.track(me(ctx), order_id)
@mcp.tool()
def cancel_order(ctx: Context, order_id: str) -> Order:
    """Cancel an order that is still PLACED or ACCEPTED."""
    return core.cancel(me(ctx), order_id)

def api(path, method="POST"):
    def wrap(fn):
        async def handler(req):
            try:
                body = await req.json() if method in ("POST", "PUT") else dict(req.query_params)
                return JSONResponse(fn(req, body))
            except PermissionError: return JSONResponse({"error": "unauthorized"}, 401)
            except (ValueError, KeyError, TypeError) as e: return JSONResponse({"error": str(e)}, 400)
        mcp.custom_route(path, methods=[method])(handler)
    return wrap
def auth(req):
    if uid := core.user_for(bearer(req)): return uid
    raise PermissionError

api("/api/auth/signup")(lambda r, b: {"token": core.signup(b["email"], b["password"], b["profile"])})
api("/api/auth/login")(lambda r, b: {"token": core.login(b["email"], b["password"])})
# Open by contract: it only ever creates a new, empty user.
api("/api/eval/token")(lambda r, b: {"token": core.signup(f"eval-{os.urandom(8).hex()}@test", os.urandom(16).hex(), b)})
api("/api/profile", "GET")(lambda r, b: core.profile(auth(r)))
api("/api/profile", "PUT")(lambda r, b: core.set_profile(auth(r), b) or core.profile(auth(r)))
api("/api/cart", "GET")(lambda r, b: core.cart(auth(r)))
api("/api/orders/{order_id}", "GET")(lambda r, b: core.track(auth(r), r.path_params["order_id"]))

@mcp.custom_route("/api/chat", methods=["POST"])
async def chat(req):
    try:
        body = await req.json()
        if not isinstance(body, dict):
            return JSONResponse({"error": "request body must be a JSON object"}, 400)
        uid = auth(req)
        token = bearer(req)
    except PermissionError:
        return JSONResponse({"error": "unauthorized"}, 401)
    except (ValueError, KeyError, TypeError) as e:
        return JSONResponse({"error": str(e)}, 400)
    from genie import stream_chat
    async def events():
        async for event in stream_chat(uid, token, body):
            yield "data: " + json.dumps(event, ensure_ascii=True) + "\n\n"
    return StreamingResponse(events(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

@mcp.custom_route("/", methods=["GET"])
async def index(req):
    return FileResponse(WEB / "index.html")

@mcp.custom_route("/app.js", methods=["GET"])
async def app_js(req):
    return FileResponse(WEB / "app.js", media_type="text/javascript")

@mcp.custom_route("/style.css", methods=["GET"])
async def style_css(req):
    return FileResponse(WEB / "style.css", media_type="text/css")

class RequireToken:
    def __init__(self, app): self.app = app
    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"].startswith("/mcp"):
            head = dict(scope["headers"]).get(b"authorization", b"").decode()
            if not core.user_for(head.removeprefix("Bearer ").strip()):
                return await JSONResponse({"error": "unauthorized"}, 401)(scope, receive, send)
        await self.app(scope, receive, send)

app = RequireToken(mcp.streamable_http_app())
if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
