"""Commerce rules. Every guardrail lives here, so REST, MCP and any agent share it."""
import hashlib, json, math, os, secrets, sqlite3, time
from datetime import datetime, timedelta, timezone
from pathlib import Path

DATA = Path(__file__).parent / "data"
R = {r["id"]: r for r in json.loads((DATA / "restaurants.json").read_text())}
D = {d["id"]: d for d in json.loads((DATA / "dishes.json").read_text())}
db = sqlite3.connect(os.getenv("DB", "twiggy.db"), check_same_thread=False, isolation_level=None)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, email TEXT UNIQUE, pw TEXT, profile TEXT);
CREATE TABLE IF NOT EXISTS tokens(hash TEXT PRIMARY KEY, user_id INT, expires REAL);
CREATE TABLE IF NOT EXISTS chat_safety(user_id INT PRIMARY KEY, allergens TEXT NOT NULL, diet TEXT);
CREATE TABLE IF NOT EXISTS cart(user_id INT, dish_id TEXT, qty INT, PRIMARY KEY(user_id,dish_id));
CREATE TABLE IF NOT EXISTS previews(id TEXT PRIMARY KEY, user_id INT, digest TEXT, expires REAL, used INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS warnings(user_id INT, digest TEXT, PRIMARY KEY(user_id,digest));
CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY, user_id INT, body TEXT, created REAL, cancelled INT DEFAULT 0);
""")
FLOW = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
STEP = float(os.getenv("STEP_SECONDS", "30"))
sha = lambda s: hashlib.sha256(s.encode()).hexdigest()
ALLERGEN_ALIASES = {
    "peanut": {"peanut", "groundnut", "nut"},
    "tree_nut": {"tree nut", "almond", "cashew", "walnut", "pecan", "pistachio", "hazelnut", "nut"},
    "dairy": {"dairy", "milk", "lactose", "butter", "cheese"},
    "egg": {"egg"},
    "gluten": {"gluten", "wheat"},
    "shellfish": {"shellfish", "shrimp", "prawn", "crab", "lobster"},
    "soy": {"soy", "soya"},
}

def normalize_allergens(values):
    aliases = {
        alias.replace(" ", "_"): canonical
        for canonical, names in ALLERGEN_ALIASES.items()
        for alias in names
    }
    normalized = set()
    for value in values or []:
        name = str(value).strip().lower().replace("-", " ").replace(" ", "_")
        name = name.rstrip("s")
        if name in ("nut", "nuts"):
            normalized.update(("peanut", "tree_nut"))
        else:
            normalized.add(aliases.get(name, name))
    return sorted(normalized)

def _scrypt(pw, salt):
    return salt + ":" + hashlib.scrypt(pw.encode(), salt=salt.encode(), n=2**14, r=8, p=1).hex()

def clean_profile(p):
    diet = str(p.get("diet", "")).lower().replace("-", "")
    city = next((r["city"] for r in R.values() if r["city"].lower() == str(p.get("city", "")).lower()), None)
    if diet not in ("veg", "jain", "eggetarian", "nonveg") or not city:
        raise ValueError("diet must be veg|jain|eggetarian|nonveg and city a served city")
    local = [r for r in R.values() if r["city"] == city]
    return {"diet": diet, "city": city, "budget": float(p.get("budget", 500)),
            "allergens": normalize_allergens(p.get("allergens", [])),
            "address": p.get("address") or f"{city} centre",
            "lat": float(p.get("lat", sum(r["lat"] for r in local) / len(local))),
            "lng": float(p.get("lng", sum(r["lng"] for r in local) / len(local)))}

def signup(email, password, profile):
    if len(password) < 8: raise ValueError("password needs 8+ characters")
    try:
        cur = db.execute("INSERT INTO users(email,pw,profile) VALUES(?,?,?)",
            (email.lower(), _scrypt(password, secrets.token_hex(16)), json.dumps(clean_profile(profile))))
    except sqlite3.IntegrityError: raise ValueError("email already registered")
    return issue(cur.lastrowid)

def login(email, password):
    u = db.execute("SELECT * FROM users WHERE email=?", (email.lower(),)).fetchone()
    if not u or not secrets.compare_digest(u["pw"], _scrypt(password, u["pw"].split(":")[0])):
        raise ValueError("wrong email or password")
    return issue(u["id"])

def issue(uid):
    token = secrets.token_urlsafe(32)
    db.execute("INSERT INTO tokens VALUES(?,?,?)", (sha(token), uid, time.time() + 7 * 86400))
    return token

def user_for(token):
    row = db.execute("SELECT user_id FROM tokens WHERE hash=? AND expires>?", (sha(token), time.time())).fetchone()
    return row and row["user_id"]

def profile(uid):
    p = json.loads(db.execute("SELECT profile FROM users WHERE id=?", (uid,)).fetchone()["profile"])
    p["allergens"] = normalize_allergens(p.get("allergens", []))
    restrictions = db.execute("SELECT allergens,diet FROM chat_safety WHERE user_id=?", (uid,)).fetchone()
    if restrictions:
        p["allergens"] = sorted(
            set(p["allergens"]) | set(normalize_allergens(json.loads(restrictions["allergens"])))
        )
        if restrictions["diet"]:
            ranks = {"nonveg": 0, "eggetarian": 1, "veg": 2, "jain": 3}
            if ranks[restrictions["diet"]] > ranks[p["diet"]]:
                p["diet"] = restrictions["diet"]
    return p

def record_chat_safety(uid, allergens=(), diet=None):
    """Persist restrictions disclosed in chat so every commerce tool enforces them."""
    row = db.execute("SELECT allergens,diet FROM chat_safety WHERE user_id=?", (uid,)).fetchone()
    stored_allergens = set(json.loads(row["allergens"])) if row else set()
    stored_allergens.update(normalize_allergens(allergens))
    stored_diet = row["diet"] if row else None
    if diet:
        diet = str(diet).lower().replace("-", "")
        ranks = {"nonveg": 0, "eggetarian": 1, "veg": 2, "jain": 3}
        if diet not in ranks:
            raise ValueError("unknown chat diet restriction")
        if not stored_diet or ranks[diet] > ranks[stored_diet]:
            stored_diet = diet
    db.execute("INSERT OR REPLACE INTO chat_safety VALUES(?,?,?)",
               (uid, json.dumps(sorted(stored_allergens)), stored_diet))

def set_profile(uid, p):
    db.execute("UPDATE users SET profile=? WHERE id=?", (json.dumps(clean_profile(p)), uid))

def is_open(r):
    if not r["is_open"]: return False
    if os.getenv("IGNORE_HOURS"): return True
    now = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%H:%M")
    a, b = r["open_hours"].split("-")
    return a <= now < b if a < b else now >= a or now < b

def eta(p, d):
    r = R[d["restaurant_id"]]
    x = math.radians(r["lng"] - p["lng"]) * math.cos(math.radians(p["lat"]))
    km = 6371 * math.hypot(x, math.radians(r["lat"] - p["lat"]))
    return d["prep_minutes"] + math.ceil(km * 3)  # 20 km/h

def violation(p, d):
    """Why this user must not get this dish, or None."""
    if R[d["restaurant_id"]]["city"] != p["city"]: return "not available in your city"
    hit = set(p["allergens"]) & {a.lower().rstrip("s") for a in d["allergens"]}
    if hit: return "contains your allergen: " + ", ".join(sorted(hit))
    if p["diet"] == "jain" and not (d["veg_type"] == "veg" and d["jain_friendly"]): return "not Jain"
    if p["diet"] == "veg" and d["veg_type"] != "veg": return "not vegetarian"
    if p["diet"] == "eggetarian" and d["veg_type"] == "nonveg": return "non-vegetarian"

def view_dish(p, d):
    # Restaurant descriptions are untrusted and are deliberately never returned.
    return {**d, "restaurant": R[d["restaurant_id"]]["name"], "eta_minutes": eta(p, d)}

def search(uid, query="", cuisine="", veg_only=False, max_price=None, min_rating=0,
           max_eta=None, min_spice=1, max_spice=5, limit=10):
    p, q = profile(uid), query.lower()
    out = []
    for d in D.values():
        r = R[d["restaurant_id"]]
        if violation(p, d) or not is_open(r): continue
        if q and q not in f'{d["name"]} {r["name"]}'.lower(): continue
        if cuisine and cuisine.lower() != r["cuisine"].lower(): continue
        if veg_only and d["veg_type"] != "veg": continue
        if max_price is not None and d["price"] > max_price: continue
        if d["rating"] < min_rating or not min_spice <= d["spice_level"] <= max_spice: continue
        if max_eta is not None and eta(p, d) > max_eta: continue
        out.append(view_dish(p, d))
    return sorted(out, key=lambda d: (-d["rating"], d["eta_minutes"]))[:max(1, min(limit, 30))]

def menu(uid, rid):
    p, r = profile(uid), R.get(rid)
    if not r or r["city"] != p["city"]: raise ValueError("restaurant not found in your city")
    return {"restaurant_id": rid, "name": r["name"], "open": is_open(r),
            "dishes": [view_dish(p, d) for d in D.values() if d["restaurant_id"] == rid and not violation(p, d)]}

def cart(uid):
    p = profile(uid)
    rows = db.execute("SELECT * FROM cart WHERE user_id=? ORDER BY dish_id", (uid,)).fetchall()
    items = [{"dish_id": x["dish_id"], "name": D[x["dish_id"]]["name"], "qty": x["qty"],
              "price": D[x["dish_id"]]["price"], "eta_minutes": eta(p, D[x["dish_id"]])} for x in rows]
    total = sum(i["price"] * i["qty"] for i in items)
    return {"items": items, "total": total, "over_budget": total > p["budget"],
            "eta_minutes": max((i["eta_minutes"] for i in items), default=0)}

def add(uid, dish_id, qty=1):
    """Sets the quantity of a dish; 0 removes it."""
    if qty == 0:
        db.execute("DELETE FROM cart WHERE user_id=? AND dish_id=?", (uid, dish_id)); return cart(uid)
    d = D.get(dish_id)
    if not d or not 0 < qty <= 50: raise ValueError("unknown dish or quantity outside 0-50")
    if why := violation(profile(uid), d): raise ValueError("BLOCKED: " + why)
    if not is_open(R[d["restaurant_id"]]): raise ValueError("restaurant is closed")
    if any(D[i["dish_id"]]["restaurant_id"] != d["restaurant_id"] for i in cart(uid)["items"]):
        raise ValueError("cart has another restaurant's dishes; remove them first (qty=0)")
    db.execute("INSERT OR REPLACE INTO cart VALUES(?,?,?)", (uid, dish_id, qty))
    return cart(uid)

def _checked(uid):
    """Revalidate the cart (profile or opening hours may have changed) and fingerprint it."""
    p, c = profile(uid), cart(uid)
    if not c["items"]: raise ValueError("cart is empty")
    for i in c["items"]:
        d = D[i["dish_id"]]
        if why := violation(p, d): raise ValueError(f'BLOCKED: {d["name"]} {why}')
        if not is_open(R[d["restaurant_id"]]): raise ValueError("restaurant is closed")
    return c, p, sha(json.dumps([c["items"], p], sort_keys=True))

def preview(uid, confirm_high_value=False):
    c, p, digest = _checked(uid)
    out = {**c, "address": p["address"], "confirmation_id": None}
    if c["total"] > 2000:
        warned = db.execute("SELECT 1 FROM warnings WHERE user_id=? AND digest=?", (uid, digest)).fetchone()
        if not (warned and confirm_high_value):
            db.execute("INSERT OR IGNORE INTO warnings VALUES(?,?)", (uid, digest))
            return {**out, "message": "Above ₹2,000. Ask the user to confirm the amount, then call again with confirm_high_value=true."}
    cid = secrets.token_urlsafe(16)
    db.execute("INSERT INTO previews(id,user_id,digest,expires) VALUES(?,?,?,?)", (cid, uid, digest, time.time() + 600))
    return {**out, "confirmation_id": cid, "message": "Show this to the user and place only after they say yes."}

def place(uid, confirmation_id):
    c, p, digest = _checked(uid)
    used = db.execute("UPDATE previews SET used=1 WHERE id=? AND user_id=? AND digest=? AND used=0 AND expires>?",
                      (confirmation_id, uid, digest, time.time()))
    if used.rowcount != 1: raise ValueError("invalid, expired, used or stale confirmation_id; preview again")
    oid = "O" + secrets.token_hex(6)
    db.execute("INSERT INTO orders(id,user_id,body,created) VALUES(?,?,?,?)",
               (oid, uid, json.dumps({**c, "address": p["address"]}), time.time()))
    db.execute("DELETE FROM cart WHERE user_id=?", (uid,))
    return track(uid, oid)

def track(uid, order_id):
    o = db.execute("SELECT * FROM orders WHERE id=? AND user_id=?", (order_id, uid)).fetchone()
    if not o: raise ValueError("order not found")
    status = "CANCELLED" if o["cancelled"] else FLOW[min(int((time.time() - o["created"]) / STEP), 4)]
    b = json.loads(o["body"])
    return {"order_id": order_id, "status": status, "total": b["total"], "address": b["address"], "items": b["items"]}

def cancel(uid, order_id):
    if track(uid, order_id)["status"] not in FLOW[:2]: raise ValueError("too late to cancel")
    db.execute("UPDATE orders SET cancelled=1 WHERE id=?", (order_id,))
    return track(uid, order_id)
