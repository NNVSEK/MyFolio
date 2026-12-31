import csv
import hashlib
import io
import json
import os
import re
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from functools import wraps
from urllib.parse import urlsplit

import segno
from flask import Flask, Response, abort, g, jsonify, request, send_file
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash

from . import __version__, db, demo, updater, reader, security

KINDS = ["FHSA", "RRSP", "TFSA", "RESP", "Non-registered", "Other"]
FMT = "%Y-%m-%dT%H:%M:%S"
TEST = os.environ.get("MODE", "") == "test"
HTTPS_ONLY = os.environ.get("HTTPS_ONLY", "0") == "1"
COOKIE = "myfolio_test" if TEST else "myfolio"
SESSION_DAYS = 30
MIN_PASSWORD = 12
PREFS = {
    "theme": {"auto", "light", "dark"}, "accent": {"teal", "blue", "violet", "amber", "rose"},
    "setup": {"accounts", "values", "done"}, "total": {"0", "1"},
}

app = Flask(__name__, static_folder="static", static_url_path="/static")
app.config.update(MAX_CONTENT_LENGTH=80 * 1024 * 1024, SEND_FILE_MAX_AGE_DEFAULT=0)
db.init()


class Problem(Exception):
    """A message the person can act on."""

    def __init__(self, text, status=400, **extra):
        super().__init__(text)
        self.status, self.extra = status, extra


@app.errorhandler(Problem)
def problem(e):
    return jsonify(error=str(e), **e.extra), e.status


@app.errorhandler(HTTPException)
def http_error(e):
    text = {404: "That no longer exists.", 413: "That upload is too large (80 MB maximum)."}.get(e.code, e.name)
    return jsonify(error=text), e.code


@app.errorhandler(Exception)
def crash(e):
    app.logger.exception("Unexpected error")
    return jsonify(error="Something went wrong in the app. The container log has the details."), 500


# ---------- helpers ----------

def con():
    if "con" not in g:
        g.con = db.connect()
    return g.con


@app.teardown_appcontext
def close(exc):
    c = g.pop("con", None)
    if c:
        c.close()  # anything not committed is rolled back


def now():
    return datetime.now().strftime(FMT)


def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise Problem("The request was incomplete.")
    return data


def text(data, key, limit=80, need=None):
    value = re.sub(r"\s+", " ", str(data.get(key) or "")).strip()[:limit]
    if need and not value:
        raise Problem(need)
    return value


def number(data, key):
    try:
        return int(data.get(key))
    except (TypeError, ValueError):
        raise Problem("Choose an account.") from None


def parse_time(value):
    for fmt in (FMT, "%Y-%m-%dT%H:%M"):
        try:
            when = datetime.strptime(str(value or ""), fmt)
            break
        except ValueError:
            continue
    else:
        raise Problem("Enter a date and time.")
    if when > datetime.now() + timedelta(days=1):
        raise Problem("That date is in the future.")
    if when.year < 1990:
        raise Problem("That date is too far in the past.")
    return when.strftime(FMT)


def parse_money(value, zero=True):
    clean = re.sub(r"[$,\s]", "", str(value if value is not None else ""))
    try:
        amount = Decimal(clean)
        good = amount.is_finite() and 0 <= amount <= 10**10 and amount == round(amount, 2)
    except InvalidOperation:
        good = False
    if not good:
        raise Problem(f"“{str(value)[:30]}” is not a valid amount." if clean else "Enter an amount.")
    if not amount and not zero:
        raise Problem("Enter an amount above zero.")
    return int(amount * 100)


# ---------- sign-in ----------

def hashed(token):
    return hashlib.sha256(token.encode()).hexdigest()


@app.before_request
def guard():
    if request.path == "/health" or request.endpoint == "static":
        return
    if request.method not in ("GET", "HEAD"):
        # A page on another site can't add this header, so it can't act on your behalf.
        origin = request.headers.get("Origin")
        if request.headers.get("X-MyFolio") != "1" or (origin and urlsplit(origin).netloc != request.host):
            abort(403)
    g.user = None
    token = request.cookies.get(COOKIE)
    if token:
        row = con().execute("SELECT u.*, s.hash AS session, s.seen FROM sessions s JOIN users u ON u.id = s.user_id "
                            "WHERE s.hash = ?", (hashed(token),)).fetchone()
        if row and time.time() - row["seen"] < SESSION_DAYS * 86400:
            g.user = row
            if time.time() - row["seen"] > 3600:
                con().execute("UPDATE sessions SET seen = ? WHERE hash = ?", (time.time(), row["session"]))
                con().commit()


def signed_in(fn):
    @wraps(fn)
    def inner(*a, **k):
        if not g.user:
            raise Problem("Please sign in.", 401)
        return fn(*a, **k)
    return inner


@app.after_request
def headers(resp):
    resp.headers["Content-Security-Policy"] = (
        "default-src 'none'; script-src 'self'; style-src 'self'; style-src-attr 'unsafe-inline'; font-src 'self'; "
        "img-src 'self' data: blob:; connect-src 'self'; manifest-src 'self'; form-action 'self'; "
        "frame-ancestors 'none'; base-uri 'none'")
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "same-origin"
    if request.endpoint != "static":
        resp.headers["Cache-Control"] = "no-store"
    return resp


def start_session(resp, uid):
    token = secrets.token_urlsafe(32)
    agent = request.headers.get("User-Agent", "")
    device = next((n for k, n in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android phone"),
                                  ("Windows", "Windows PC"), ("Macintosh", "Mac"), ("Linux", "Linux PC")) if k in agent), "Other device")
    con().execute("DELETE FROM sessions WHERE seen < ?", (time.time() - SESSION_DAYS * 86400,))
    con().execute("INSERT INTO sessions VALUES (?,?,?,?,?)", (hashed(token), uid, device, time.time(), time.time()))
    con().commit()
    resp.set_cookie(COOKIE, token, max_age=SESSION_DAYS * 86400, httponly=True, samesite="Strict", secure=HTTPS_ONLY)
    return resp


def check_new_password(pw):
    if not isinstance(pw, str) or len(pw) < MIN_PASSWORD:
        raise Problem(f"Use at least {MIN_PASSWORD} characters.")
    if len(pw) > 500:
        raise Problem("That password is too long.")
    return generate_password_hash(pw)


def failed(user, message, **extra):
    """Counts a wrong attempt. Five in a row pause sign-in for five minutes."""
    count = user["failures"] + 1
    if count >= 5:
        con().execute("UPDATE users SET failures = 0, locked_until = ? WHERE id = ?", (time.time() + 300, user["id"]))
    else:
        con().execute("UPDATE users SET failures = ? WHERE id = ?", (count, user["id"]))
    con().commit()
    raise Problem(message, 403, **extra)


def not_locked(user):
    if time.time() < user["locked_until"]:
        raise Problem("Too many wrong attempts. Try again in five minutes.", 429)


def the_user(data):
    """One user for now. With more, sign-in will also send a name."""
    user = con().execute("SELECT * FROM users WHERE name = ?", (text(data, "name") or "owner",)).fetchone()
    if not user:
        raise Problem("Wrong password.", 403)
    not_locked(user)
    return user


def confirm_password(data):
    not_locked(g.user)
    if not check_password_hash(g.user["password"], str(data.get("password") or "")):
        failed(g.user, "Wrong password.")


@app.post("/api/setup")
def setup():
    hashed_pw = check_new_password(body().get("password"))
    code = security.new_recovery_code()
    # One statement, so two people can't both create the first user.
    cur = con().execute("INSERT INTO users (name, password, recovery, prefs, created_at) SELECT 'owner', ?, ?, ?, ? "
                        "WHERE NOT EXISTS (SELECT 1 FROM users)",
                        (hashed_pw, security.recovery_hash(code), json.dumps({"setup": "accounts"}), now()))
    if cur.rowcount != 1:
        raise Problem("MyFolio is already set up. Please sign in.", 409)
    return start_session(jsonify(code=code), cur.lastrowid)


@app.post("/api/login")
def login():
    data = body()
    user = the_user(data)
    if not check_password_hash(user["password"], str(data.get("password") or "")):
        failed(user, "Wrong password.")
    if user["totp"]:
        if not data.get("otp"):
            return jsonify(need="otp")
        step = security.check_totp(user["totp"], str(data["otp"]), user["totp_step"])
        if not step:
            failed(user, "That code is not right, or was already used. Wait for the next one.", need="otp")
        con().execute("UPDATE users SET totp_step = ? WHERE id = ?", (step, user["id"]))
    con().execute("UPDATE users SET failures = 0 WHERE id = ?", (user["id"],))
    return start_session(jsonify(ok=True), user["id"])


@app.post("/api/recover")
def recover():
    """The recovery code sets a new password, turns 2FA off and is replaced."""
    data = body()
    user = the_user(data)
    if not secrets.compare_digest(user["recovery"], security.recovery_hash(str(data.get("code") or ""))):
        failed(user, "That recovery code is not right.")
    code = security.new_recovery_code()
    con().execute("UPDATE users SET password = ?, recovery = ?, totp = NULL, failures = 0 WHERE id = ?",
                  (check_new_password(data.get("password")), security.recovery_hash(code), user["id"]))
    con().execute("DELETE FROM sessions WHERE user_id = ?", (user["id"],))
    return start_session(jsonify(code=code), user["id"])


@app.post("/api/logout")
@signed_in
def logout():
    con().execute("DELETE FROM sessions WHERE hash = ?", (g.user["session"],))
    con().commit()
    resp = jsonify(ok=True)
    resp.delete_cookie(COOKIE)
    return resp


@app.post("/api/logout-others")
@signed_in
def logout_others():
    con().execute("DELETE FROM sessions WHERE user_id = ? AND hash != ?", (g.user["id"], g.user["session"]))
    con().commit()
    return jsonify(ok=True)


@app.post("/api/password")
@signed_in
def change_password():
    data = body()
    confirm_password(data)
    con().execute("UPDATE users SET password = ? WHERE id = ?", (check_new_password(data.get("new")), g.user["id"]))
    con().execute("DELETE FROM sessions WHERE user_id = ? AND hash != ?", (g.user["id"], g.user["session"]))
    con().commit()
    return jsonify(ok=True)


@app.post("/api/recovery")
@signed_in
def new_recovery():
    confirm_password(body())
    code = security.new_recovery_code()
    con().execute("UPDATE users SET recovery = ? WHERE id = ?", (security.recovery_hash(code), g.user["id"]))
    con().commit()
    return jsonify(code=code)


@app.post("/api/2fa/start")
@signed_in
def twofa_start():
    secret = security.new_totp_secret()
    buf = io.BytesIO()
    segno.make(security.totp_uri(secret, g.user["name"]), error="m").save(buf, kind="svg", scale=5, border=2, light="#fff")
    return jsonify(secret=secret, qr=buf.getvalue().decode())


@app.post("/api/2fa/confirm")
@signed_in
def twofa_confirm():
    data = body()
    if g.user["totp"]:
        raise Problem("Two-step sign-in is already on.")
    secret = str(data.get("secret") or "")
    if not re.fullmatch(r"[A-Z2-7]{32}", secret):
        raise Problem("Start again to get a new code to scan.")
    step = security.check_totp(secret, str(data.get("otp") or ""))
    if not step:
        raise Problem("That code is not right. Check that the clock on this server and your phone are correct.")
    con().execute("UPDATE users SET totp = ?, totp_step = ? WHERE id = ?", (secret, step, g.user["id"]))
    con().commit()
    return jsonify(ok=True)


@app.post("/api/2fa/off")
@signed_in
def twofa_off():
    confirm_password(body())
    con().execute("UPDATE users SET totp = NULL WHERE id = ?", (g.user["id"],))
    con().commit()
    return jsonify(ok=True)


# ---------- everything the page shows ----------

@app.get("/api/state")
def state():
    if not g.user:
        exists = con().execute("SELECT 1 FROM users").fetchone()
        return jsonify(signedIn=False, setup=not exists, test=TEST)
    uid = g.user["id"]
    accounts = {a["id"]: {"id": a["id"], "source": a["source"], "kind": a["kind"], "name": a["name"],
                          "colour": a["colour"], "on": bool(a["shown"]), "p": [], "m": []}
                for a in con().execute("SELECT * FROM accounts WHERE user_id = ? ORDER BY id", (uid,))}
    for s in con().execute("SELECT s.* FROM snapshots s JOIN accounts a ON a.id = s.account_id WHERE a.user_id = ? "
                           "ORDER BY s.taken_at", (uid,)):
        accounts[s["account_id"]]["p"].append({"id": s["id"], "t": s["taken_at"], "v": s["cad"] / 100,
                                               "usd": s["usd"] / 100, "how": s["how"], "up": s["uploaded_at"]})
    for m in con().execute("SELECT m.* FROM transfers m JOIN accounts a ON a.id = m.account_id WHERE a.user_id = ? "
                           "ORDER BY m.happened_at", (uid,)):
        accounts[m["account_id"]]["m"].append({"id": m["id"], "t": m["happened_at"], "v": m["cad"] / 100, "note": m["note"]})
    held = {}
    for h in con().execute("SELECT h.* FROM holdings h JOIN accounts a ON a.id = h.account_id WHERE a.user_id = ? "
                           "ORDER BY h.symbol", (uid,)):
        held[h["id"]] = {"id": h["id"], "symbol": h["symbol"], "kind": h["kind"], "cur": h["currency"],
                         "colour": h["colour"], "on": bool(h["shown"]), "p": []}
        accounts[h["account_id"]].setdefault("h", []).append(held[h["id"]])
    for v in con().execute("SELECT v.* FROM holding_values v JOIN holdings h ON h.id = v.holding_id "
                           "JOIN accounts a ON a.id = h.account_id WHERE a.user_id = ? ORDER BY v.taken_at", (uid,)):
        held[v["holding_id"]]["p"].append({"id": v["id"], "t": v["taken_at"], "v": v["value"] / 100, "u": v["units"],
                                           "price": v["price"], "avg": v["average"], "rate": v["rate"], "how": v["how"]})
    rows = lambda sql: [dict(r) for r in con().execute(sql, (uid,))]
    saved, chosen = db.backups(), db.settings()
    return jsonify(
        signedIn=True, test=TEST, version=__version__, kinds=KINDS, accounts=list(accounts.values()), twofa=bool(g.user["totp"]),
        prefs=json.loads(g.user["prefs"]), now=now(), every=chosen["every"], keep=chosen["keep"], tz=db.time_zone(),
        backupPassword=bool(chosen["backup_password"]), update=update_state(),
        goals=[{"id": r["id"], "name": r["name"], "target": r["target"] / 100,
                "scope": [int(i) for i in r["scope"].split(",") if i]} for r in rows("SELECT * FROM goals WHERE user_id = ? ORDER BY id")],
        learned=rows("SELECT source, key, seen, account_id, hits FROM aliases WHERE user_id = ? ORDER BY source, seen"),
        devices=[r["agent"] for r in rows("SELECT agent FROM sessions WHERE user_id = ? ORDER BY seen DESC")],
        pending=[r["id"] for r in rows("SELECT id FROM uploads WHERE user_id = ? AND status = 'pending' ORDER BY uploaded_at")],
        backups=[{"name": p.name, "t": db.made(p).strftime(FMT)} for p in saved])


@app.post("/api/prefs")
@signed_in
def prefs():
    data, saved = body(), json.loads(g.user["prefs"])
    for key, value in data.items():
        if key == "step" and (value == "auto" or re.fullmatch(r"\d{1,7}(\.\d{1,2})?", str(value)) and float(value) >= 1):
            saved[key] = str(value)
        elif key in PREFS and value in PREFS[key]:
            saved[key] = value
        else:
            raise Problem("That setting is not valid.")
    con().execute("UPDATE users SET prefs = ? WHERE id = ?", (json.dumps(saved), g.user["id"]))
    con().commit()
    return jsonify(ok=True)


# ---------- accounts, values, deposits, goals ----------

def account(aid):
    return con().execute("SELECT * FROM accounts WHERE id = ? AND user_id = ?", (aid, g.user["id"])).fetchone() \
        or abort(404)


def add_account(source, kind, name=""):
    if kind not in KINDS:
        raise Problem("Choose an account type.")
    taken = {r["name"].lower() for r in con().execute("SELECT name FROM accounts WHERE user_id = ?", (g.user["id"],))}
    if name:
        if name.lower() in taken:
            raise Problem(f"You already have an account called {name}.")
    else:
        base = name = f"{source} {kind}"
        n = 2
        while name.lower() in taken:
            name, n = f"{base} {n}", n + 1
    used = {r["colour"] for r in con().execute("SELECT colour FROM accounts WHERE user_id = ?", (g.user["id"],))}
    colour = next(i for i in range(len(used) + 1) if i not in used)
    return con().execute("INSERT INTO accounts (user_id, source, kind, name, colour, created_at) VALUES (?,?,?,?,?,?)",
                         (g.user["id"], source, kind, name, colour, now())).lastrowid


@app.post("/api/accounts")
@signed_in
def create_account():
    d = body()
    aid = add_account(text(d, "source", 40, "Enter where the account is held."), d.get("kind"), text(d, "name"))
    con().commit()
    return jsonify(id=aid)


@app.post("/api/accounts/show")
@signed_in
def show_accounts():
    d = body()
    ids = [i for i in d.get("ids", []) if isinstance(i, int)]
    con().execute("UPDATE accounts SET shown = 0 WHERE user_id = ?", (g.user["id"],))
    con().executemany("UPDATE accounts SET shown = 1 WHERE id = ? AND user_id = ?", [(i, g.user["id"]) for i in ids])
    mine = "account_id IN (SELECT id FROM accounts WHERE user_id = ?)"
    con().execute(f"UPDATE holdings SET shown = 0 WHERE {mine}", (g.user["id"],))
    con().executemany(f"UPDATE holdings SET shown = 1 WHERE id = ? AND {mine}",
                      [(i, g.user["id"]) for i in d.get("holdings", []) if isinstance(i, int)])
    con().commit()
    return jsonify(ok=True)


@app.post("/api/accounts/<int:aid>")
@signed_in
def edit_account(aid):
    account(aid)
    d = body()
    name = text(d, "name", 80, "Enter a name.")
    if d.get("kind") not in KINDS:
        raise Problem("Choose an account type.")
    if con().execute("SELECT 1 FROM accounts WHERE user_id = ? AND id != ? AND lower(name) = lower(?)",
                     (g.user["id"], aid, name)).fetchone():
        raise Problem(f"You already have an account called {name}.")
    con().execute("UPDATE accounts SET name = ?, kind = ?, source = ? WHERE id = ?",
                  (name, d["kind"], text(d, "source", 40, "Enter where the account is held."), aid))
    con().commit()
    return jsonify(ok=True)


@app.delete("/api/accounts/<int:aid>")
@signed_in
def delete_account(aid):
    account(aid)
    con().execute("DELETE FROM accounts WHERE id = ?", (aid,))
    con().commit()
    return jsonify(ok=True)


@app.post("/api/accounts/<int:aid>/merge")
@signed_in
def merge(aid):
    account(aid)
    target = account(number(body(), "into"))["id"]
    if target == aid:
        raise Problem("Choose a different account.")
    if con().execute("SELECT 1 FROM snapshots a JOIN snapshots b ON a.taken_at = b.taken_at "
                     "WHERE a.account_id = ? AND b.account_id = ?", (aid, target)).fetchone():
        raise Problem("Both accounts have a value for the same date and time, so they can't be merged.")
    for h in con().execute("SELECT * FROM holdings WHERE account_id = ?", (aid,)).fetchall():
        same = con().execute("SELECT id FROM holdings WHERE account_id = ? AND symbol = ? AND currency = ?",
                             (target, h["symbol"], h["currency"])).fetchone()
        if same:
            con().execute("DELETE FROM holding_values WHERE holding_id = ? AND taken_at IN "
                          "(SELECT taken_at FROM holding_values WHERE holding_id = ?)", (h["id"], same["id"]))
            con().execute("UPDATE holding_values SET holding_id = ? WHERE holding_id = ?", (same["id"], h["id"]))
    for table in ("snapshots", "transfers", "aliases"):
        con().execute(f"UPDATE {table} SET account_id = ? WHERE account_id = ?", (target, aid))
    con().execute("UPDATE OR IGNORE holdings SET account_id = ? WHERE account_id = ?", (target, aid))
    con().execute("DELETE FROM accounts WHERE id = ?", (aid,))
    con().commit()
    return jsonify(ok=True)


def add_value(aid, taken, cad, usd=0, how="typed", uploaded=None, market=None, profit=None):
    if con().execute("SELECT 1 FROM snapshots WHERE account_id = ? AND taken_at = ?", (aid, taken)).fetchone():
        raise Problem(f"{account(aid)['name']} already has a value for that exact date and time.")
    return con().execute("INSERT INTO snapshots (account_id, how, taken_at, uploaded_at, cad, usd, market, profit) "
                         "VALUES (?,?,?,?,?,?,?,?)", (aid, how, taken, uploaded or now(), cad, usd, market, profit)).lastrowid


@app.post("/api/values")
@signed_in
def create_values():
    """One or more typed values. All are saved, or none."""
    d = body()
    rows = d.get("rows")
    if not isinstance(rows, list) or not rows:
        raise Problem("There is nothing to save.")
    taken = parse_time(d.get("t"))
    how = "screenshot" if d.get("how") == "screenshot" else "typed"
    ids = [add_value(account(number(r, "account"))["id"], taken, parse_money(r.get("v")), parse_money(r.get("usd") or 0), how)
           for r in rows]
    con().commit()
    return jsonify(ids=ids)


# ---------- stocks and funds ----------

def parse_decimal(value, what):
    clean = re.sub(r"[$,\s]", "", str(value if value is not None else ""))
    if not clean:
        return ""
    if not re.fullmatch(r"\d{1,10}(\.\d{1,8})?", clean):
        raise Problem(f"“{str(value)[:30]}” is not a valid {what}.")
    return format(Decimal(clean).normalize(), "f")


def holding(hid):
    return con().execute("SELECT h.*, a.name AS account FROM holdings h JOIN accounts a ON a.id = h.account_id "
                         "WHERE h.id = ? AND a.user_id = ?", (hid, g.user["id"])).fetchone() or abort(404)


def add_holding(aid, symbol, kind, currency):
    """Finds the stock or fund in the account, or adds it."""
    if kind not in ("stock", "fund") or currency not in ("cad", "usd"):
        raise Problem("Choose stock or fund, and its currency.")
    if kind == "stock":
        symbol = symbol.upper()
    row = con().execute("SELECT id FROM holdings WHERE account_id = ? AND symbol = ? AND currency = ?",
                        (aid, symbol, currency)).fetchone()
    if row:
        return row["id"]
    used = {r["colour"] for r in con().execute("SELECT colour FROM holdings WHERE account_id = ?", (aid,))}
    colour = next(i for i in range(len(used) + 1) if i not in used)
    return con().execute("INSERT INTO holdings (account_id, symbol, kind, currency, colour) VALUES (?,?,?,?,?)",
                         (aid, symbol, kind, currency, colour)).lastrowid


def add_holding_value(hid, taken, value, units="", price="", average="", how="typed", uploaded=None, rate=None):
    if con().execute("SELECT 1 FROM holding_values WHERE holding_id = ? AND taken_at = ?", (hid, taken)).fetchone():
        raise Problem(f"{holding(hid)['symbol']} already has a value for that exact date and time.")
    return con().execute("INSERT INTO holding_values (holding_id, how, taken_at, uploaded_at, value, units, price, average, rate) "
                         "VALUES (?,?,?,?,?,?,?,?,?)", (hid, how, taken, uploaded or now(), value, units, price, average, rate)).lastrowid


@app.post("/api/holdings")
@signed_in
def type_holding():
    """A typed value for a stock or fund, new or already known."""
    d = body()
    aid = account(number(d, "account"))["id"]
    hid = add_holding(aid, text(d, "symbol", 60, "Enter the symbol or fund name."), d.get("kind"), d.get("cur"))
    units, price = parse_decimal(d.get("u"), "number of units"), parse_decimal(d.get("price"), "price")
    if str(d.get("v") or "").strip():
        value = parse_money(d["v"])
    elif units and price:
        value = int((Decimal(units) * Decimal(price) * 100).to_integral_value())
    else:
        raise Problem("Enter the value, or the units and the price.")
    rate = 1.0 if d.get("cur") == "cad" else d.get("rate") if isinstance(d.get("rate"), (int, float)) and 0.5 < d["rate"] < 3 else None
    how = "screenshot" if d.get("how") == "screenshot" else "typed"
    vid = add_holding_value(hid, parse_time(d.get("t")), value, units, price, parse_decimal(d.get("avg"), "average cost"), how, None, rate)
    con().commit()
    return jsonify(id=vid, holding=hid)


@app.post("/api/holdings/<int:hid>")
@signed_in
def edit_holding(hid):
    h, d = holding(hid), body()
    symbol = text(d, "symbol", 60, "Enter the symbol or fund name.")
    if d.get("kind") not in ("stock", "fund"):
        raise Problem("Choose stock or fund.")
    if con().execute("SELECT 1 FROM holdings WHERE account_id = ? AND symbol = ? AND currency = ? AND id != ?",
                     (h["account_id"], symbol, h["currency"], hid)).fetchone():
        raise Problem(f"{h['account']} already has {symbol}.")
    con().execute("UPDATE holdings SET symbol = ?, kind = ? WHERE id = ?", (symbol, d["kind"], hid))
    con().commit()
    return jsonify(ok=True)


@app.post("/api/transfers")
@signed_in
def create_transfer():
    d = body()
    aid = account(number(d, "account"))["id"]
    amount = parse_money(d.get("v"), zero=False) * (-1 if d.get("out") else 1)
    rid = con().execute("INSERT INTO transfers (account_id, happened_at, cad, note) VALUES (?,?,?,?)",
                        (aid, parse_time(d.get("t")), amount, text(d, "note", 200))).lastrowid
    con().commit()
    return jsonify(id=rid)


@app.delete("/api/<what>/<int:rid>")
@signed_in
def delete_row(what, rid):
    table = {"values": "snapshots", "transfers": "transfers", "holdings": "holdings"}.get(what)
    if what == "goals":
        cur = con().execute("DELETE FROM goals WHERE id = ? AND user_id = ?", (rid, g.user["id"]))
    elif what == "holding-values":
        cur = con().execute("DELETE FROM holding_values WHERE id = ? AND holding_id IN (SELECT h.id FROM holdings h "
                            "JOIN accounts a ON a.id = h.account_id WHERE a.user_id = ?)", (rid, g.user["id"]))
    elif table:
        cur = con().execute(f"DELETE FROM {table} WHERE id = ? AND account_id IN "
                            "(SELECT id FROM accounts WHERE user_id = ?)", (rid, g.user["id"]))
    else:
        abort(404)
    if not cur.rowcount:
        abort(404)
    con().commit()
    return jsonify(ok=True)


@app.post("/api/goals")
@signed_in
def create_goal():
    d = body()
    scope = [str(account(i)["id"]) for i in d.get("scope", []) if isinstance(i, int)]
    con().execute("INSERT INTO goals (user_id, name, target, scope) VALUES (?,?,?,?)",
                  (g.user["id"], text(d, "name", 60, "Enter a name for the goal."), parse_money(d.get("target"), zero=False), ",".join(scope)))
    con().commit()
    return jsonify(ok=True)


@app.post("/api/forget")
@signed_in
def forget():
    d = body()
    con().execute("DELETE FROM aliases WHERE user_id = ? AND source = ? AND key = ?",
                  (g.user["id"], str(d.get("source")), str(d.get("key"))))
    con().commit()
    return jsonify(ok=True)


# ---------- screenshots ----------

def key_for(name, digits):
    """What identifies an account in a screenshot: its last digits, else its name."""
    return f"#{digits}" if digits else re.sub(r"[^a-z0-9]+", " ", name.lower()).strip()


def match(row, source, used):
    """Which account a row belongs to: (account id or None, how sure)."""
    uid, key = g.user["id"], key_for(row["name"], row["number"])
    learned = con().execute("SELECT key, account_id, hits FROM aliases WHERE user_id = ? AND source = ?", (uid, source)).fetchall()
    for a in learned:
        if a["key"] == key and a["account_id"] not in used:
            return a["account_id"], "known"
    if not row["number"]:  # a slightly misread name
        close_to = [(SequenceMatcher(None, key, a["key"]).ratio(), a["account_id"]) for a in learned
                    if not a["key"].startswith("#") and a["account_id"] not in used]
        best = max(close_to, default=(0, None))
        if best[0] >= 0.9:
            return best[1], "guess"
    same = [a["id"] for a in con().execute("SELECT id FROM accounts WHERE user_id = ? AND source = ? AND kind = ?",
                                           (uid, source, row["kind"])) if a["id"] not in used]
    known = {a["account_id"] for a in learned}
    fresh = [i for i in same if i not in known]
    return (fresh[0], "guess") if len(fresh) == 1 and row["kind"] != "Other" else (None, "new")


def close_upload(uid, status):
    """Finishes an upload. Its screenshot and the text read from it are deleted."""
    con().execute("UPDATE uploads SET status = ?, reading = '{}' WHERE id = ?", (status, uid))
    for f in db.PENDING.glob(f"{uid}*.png"):
        f.unlink(missing_ok=True)


def pending(uid):
    return con().execute("SELECT * FROM uploads WHERE id = ? AND user_id = ? AND status = 'pending'",
                         (uid, g.user["id"])).fetchone() or abort(404)


NEAR = 3 * 3600  # an account screen this close in time can be used to check its stocks


def store(shots, merged=None):
    first, uid = merged or shots[0], uuid.uuid4().hex
    for i, s in enumerate(shots):
        s["im"].save(db.PENDING / f"{uid}-{i}.png")
    first["reading"]["pictures"] = len(shots)
    con().execute("INSERT INTO uploads VALUES (?,?,?,?,?,?,?,'pending',?)",
                  (uid, g.user["id"], shots[0]["sha"] if len(shots) == 1 else hashlib.sha256("".join(sorted(s["sha"] for s in shots)).encode()).hexdigest(),
                   first["name"], now(), first["taken"].strftime(FMT), first["source"], json.dumps(first["reading"])))
    con().commit()
    return uid


def join_positions(shots):
    """One list of stocks from several screenshots. A stock seen twice is counted once."""
    shots.sort(key=lambda s: s["taken"])
    merged = {**shots[-1], "reading": json.loads(json.dumps(shots[-1]["reading"]))}
    found, warnings = {}, []
    for s in shots:
        warnings += [w for w in s["reading"]["warnings"] if w not in warnings]
        for h in s["reading"]["holdings"]:
            old = found.get((h["symbol"], h["currency"]))
            if old and old["units"] != h["units"]:
                warnings.append(f"{h['symbol']} appears twice with different share counts. Please check it.")
            found[h["symbol"], h["currency"]] = h
    if len(shots) > 1 and found:  # a card cut off in one picture is normally complete in the next
        warnings = [w for w in warnings if "cut off at the edge" not in w and "No stocks were found" not in w]
    merged["reading"].update(holdings=sorted(found.values(), key=lambda h: h["symbol"]), warnings=warnings)
    return merged


def nearby_market(aid, taken):
    """The account's market value and profit from a screen saved around the same time."""
    when = datetime.strptime(taken, FMT)
    best = None
    for s in con().execute("SELECT taken_at, market, profit FROM snapshots WHERE account_id = ? AND market IS NOT NULL", (aid,)):
        gap = abs((datetime.strptime(s["taken_at"], FMT) - when).total_seconds())
        if gap < NEAR and (best is None or gap < best[0]):
            best = (gap, s["market"], s["profit"])
    return best[1:] if best else (None, None)


def check_holdings(rows, market, profit):
    """Compares the stocks with the account's market value in CAD.
    Returns (state, CAD per USD): complete, incomplete or unknown."""
    if market is None or not rows:
        return "unknown", None
    total, gain, costs = {"cad": 0, "usd": 0}, {"cad": 0, "usd": 0}, True
    for h in rows:
        total[h["cur"]] += h["value"]
        if h["units"] and h["average"]:
            gain[h["cur"]] += h["value"] - int(Decimal(h["units"]) * Decimal(h["average"]) * 100)
        else:
            costs = False
    slack = max(200, market * 0.005)
    if not total["usd"]:
        return ("complete" if abs(total["cad"] - market) <= slack else "incomplete"), None
    rate = (market - total["cad"]) / total["usd"]
    if not 1.0 < rate < 1.9:
        return "incomplete", None
    if profit is None or not costs:
        return "unknown", None
    fits = abs(gain["cad"] + gain["usd"] * rate - profit) <= slack
    return ("complete", round(rate, 6)) if fits else ("incomplete", None)


def reading_rows(r):
    return [{**h, "cur": h["currency"]} for h in r["holdings"]]


@app.post("/api/upload")
@signed_in
def upload():
    old = (datetime.now() - timedelta(days=7)).strftime(FMT)
    for u in con().execute("SELECT id FROM uploads WHERE status = 'pending' AND uploaded_at < ?", (old,)).fetchall():
        close_upload(u["id"], "expired")
    con().commit()
    # Pictures left behind, for example after restoring a backup.
    waiting = {r["id"] for r in con().execute("SELECT id FROM uploads WHERE status = 'pending'")}
    for f in db.PENDING.glob("*.png"):
        if f.stem.split("-")[0] not in waiting and time.time() - f.stat().st_mtime > 3600:
            f.unlink()
    files = [f for f in request.files.getlist("shots") if f.filename][:20]
    if not files:
        raise Problem("Choose at least one screenshot.")
    modified, ids, errors, positions, homes = request.form.getlist("modified"), [], [], {}, {}
    for i, f in enumerate(files):
        name = f.filename.replace("\\", "/").split("/")[-1][:120]
        data = f.read()
        try:
            im, taken = reader.open_image(data)
            reading = reader.read(im)
        except reader.ReadError as exc:
            errors.append(f"{name}: {exc}")
            continue
        source = "Saved in the picture"
        if taken is None and reading.screen_date:
            taken, source = datetime.fromisoformat(reading.screen_date + "T12:00:00"), "Printed on the screen, time not known"
        if taken is None:
            try:
                taken, source = datetime.fromtimestamp(int(modified[i]) / 1000), "Date of the file, please check"
            except (IndexError, ValueError, OSError, OverflowError):
                taken, source = datetime.now(), "Time of upload, please check"
        shot = {"im": im, "sha": hashlib.sha256(data).hexdigest(), "name": name, "taken": taken, "source": source,
                "reading": reading.as_dict()}
        if reading.screen == "positions":
            positions.setdefault(reading.rows[0].name.lower(), []).append(shot)
            continue
        if reading.market is not None and reading.rows:
            homes[reading.rows[0].name.lower()] = shot
        ids.append(store([shot]))
    # Screenshots of one account's stocks are checked together, after the account itself.
    for name, shots in positions.items():
        merged = join_positions(shots)
        home = homes.get(name)
        if home and abs((home["taken"] - merged["taken"]).total_seconds()) < NEAR:
            merged["reading"].update(market=home["reading"]["market"], profit=home["reading"]["profit"])
        ids.append(store(shots, merged))
    if not ids:
        raise Problem(" ".join(errors))
    return jsonify(ids=ids, errors=errors)


@app.get("/api/upload/<uid>")
@signed_in
def show_upload(uid):
    u = pending(uid)
    r = json.loads(u["reading"])
    used, rows = set(), []
    for row in r["rows"]:
        aid, sure = match(row, r["broker"], used)
        if aid:
            used.add(aid)
        rows.append({**row, "cad": row["cad"] / 100, "usd": row["usd"] / 100, "account": aid, "sure": sure})
    stocks = {}
    if r.get("screen") == "positions":
        market, profit = r.get("market"), r.get("profit")
        if market is None and rows and rows[0]["account"]:
            market, profit = nearby_market(rows[0]["account"], u["taken_at"])
        state, rate = check_holdings(reading_rows(r), market, profit)
        stocks = {"holdings": [{"symbol": h["symbol"], "cur": h["currency"], "v": h["value"] / 100, "u": h["units"],
                                "price": h["price"], "avg": h["average"]} for h in r["holdings"]],
                  "check": state, "rate": rate, "market": market / 100 if market is not None else None}
    seen = con().execute("SELECT uploaded_at FROM uploads WHERE user_id = ? AND sha256 = ? AND status = 'saved'",
                         (g.user["id"], u["sha256"])).fetchone()
    return jsonify(id=uid, file=u["filename"], source=r["broker"], rows=rows, warnings=r["warnings"],
                   total=r["total_cad"] / 100 if r["total_cad"] is not None else None, taken=u["taken_at"],
                   takenSource=u["taken_source"], screenDate=r["screen_date"], before=seen["uploaded_at"] if seen else None,
                   screen=r.get("screen", "accounts"), pictures=r.get("pictures", 1), **stocks)


@app.get("/api/shot/<uid>/<int:n>")
@signed_in
def shot(uid, n):
    pending(uid)
    path = db.PENDING / f"{uid}-{n}.png"
    return send_file(path, mimetype="image/png") if path.is_file() else abort(404)


def chosen_account(r, source):
    if r.get("account") == "new":
        return add_account(source, r.get("kind"), text(r, "newName"))
    if r.get("account") in (None, ""):
        raise Problem(f"Choose an account for {text(r, 'name', 120) or 'the new row'}.")
    return account(number(r, "account"))["id"]


def learn(source, name, digits, aid):
    """Next time this name goes straight to this account."""
    if name:
        con().execute("INSERT INTO aliases VALUES (?,?,?,?,?,1) ON CONFLICT(user_id, source, key) DO UPDATE SET "
                      "hits = CASE WHEN account_id = excluded.account_id THEN hits + 1 ELSE 1 END, "
                      "account_id = excluded.account_id, seen = excluded.seen",
                      (g.user["id"], source, key_for(name, digits), f"{name} ({digits})" if digits else name, aid))


def save_positions(u, reading, source, taken, rows, d):
    if len(rows) != 1:
        raise Problem("Choose the account these stocks are in.")
    aid = chosen_account(rows[0], source)
    items = []
    for h in d.get("holdings") or []:
        if not h.get("skip"):
            items.append({"symbol": text(h, "symbol", 60, "Every stock needs a symbol."), "cur": h.get("cur"), "value": parse_money(h.get("v")),
                          "units": parse_decimal(h.get("u"), "number of shares"), "price": parse_decimal(h.get("price"), "price"),
                          "average": parse_decimal(h.get("avg"), "average cost")})
    if not items:
        raise Problem("There is nothing to save. Discard the screenshots if you don't need them.")
    market, profit = reading.get("market"), reading.get("profit")
    if market is None:
        market, profit = nearby_market(aid, taken)
    _state, rate = check_holdings(items, market, profit)
    seen = set()
    for h in items:
        hid = add_holding(aid, h["symbol"], "stock", h["cur"])
        if hid in seen:
            raise Problem(f"{h['symbol']} is in the list twice.")
        seen.add(hid)
        add_holding_value(hid, taken, h["value"], h["units"], h["price"], h["average"], "screenshot", u["uploaded_at"],
                          1.0 if h["cur"] == "cad" else rate)
    for hid in d.get("sold") or []:
        h = holding(hid)
        if h["account_id"] == aid and hid not in seen:
            add_holding_value(hid, taken, 0, "0", "", "", "screenshot", u["uploaded_at"], 1.0 if h["currency"] == "cad" else rate)
    learn(source, text(rows[0], "name", 120), "", aid)
    close_upload(u["id"], "saved")
    con().commit()
    return jsonify(saved=len(items))


@app.post("/api/upload/<uid>")
@signed_in
def save_upload(uid):
    u, d = pending(uid), body()
    source = text(d, "source", 40, "Enter the source, such as Scotia.")
    taken = parse_time(d.get("taken"))
    rows = d.get("rows") if isinstance(d.get("rows"), list) else []
    reading = json.loads(u["reading"])
    if reading.get("screen") == "positions":
        return save_positions(u, reading, source, taken, rows, d)
    used, count = {}, 0
    for r in rows:
        if r.get("account") == "skip":
            continue
        name = text(r, "name", 120)
        aid = chosen_account(r, source)
        if aid in used:
            raise Problem(f"Two rows use the same account: {account(aid)['name']}.")
        used[aid] = True
        add_value(aid, taken, parse_money(r.get("cad")), parse_money(r.get("usd") or 0), "screenshot", u["uploaded_at"],
                  reading.get("market"), reading.get("profit"))
        learn(source, name, re.sub(r"\D", "", str(r.get("number") or ""))[:8], aid)
        count += 1
    if not count:
        raise Problem("There is nothing to save. Discard the screenshot if you don't need it.")
    close_upload(uid, "saved")
    con().commit()
    return jsonify(saved=count)


@app.delete("/api/upload/<uid>")
@signed_in
def discard(uid):
    pending(uid)
    close_upload(uid, "discarded")
    con().commit()
    return jsonify(ok=True)


# ---------- backups, export, test tools ----------

@app.post("/api/backup")
@signed_in
def backup_now():
    return jsonify(name=db.backup())


@app.post("/api/settings")
@signed_in
def change_settings():
    good = {"every": db.EVERY, "keep": db.KEEP, "tz": db.available_timezones()}
    data = body()
    if not data or any(k not in good or v not in good[k] for k, v in data.items() if isinstance(v, str)) \
            or not all(isinstance(v, str) for v in data.values()):
        raise Problem("That setting is not valid.")
    db.save_settings(data)
    return jsonify(ok=True)


@app.post("/api/backup-password")
@signed_in
def backup_password():
    """Sets it, or removes it when empty. A backup is made at once, so the newest one always matches."""
    data = body()
    confirm_password(data)
    new = data.get("new") or ""
    if new:
        check_new_password(new)
        if not new.isprintable():
            raise Problem("Use letters, numbers, spaces and signs only.")
    db.save_settings({"backup_password": new})
    return jsonify(name=db.backup())


# ---------- updates, done by the optional helper in its own container ----------

PROBLEMS = {
    "check": "The update helper couldn't look for a new version. It tries again within an hour.",
    "download": "The new version couldn't be downloaded. Nothing was changed.",
    "unhealthy": "The new version didn't start properly, so the old one was put back.",
    "folders": "The data and keys folders are not connected to real folders, so an update would delete your data. Nothing was changed.",
    "missing": "The update helper couldn't find the MyFolio container. Nothing was changed.",
    "many": "The update helper found more than one MyFolio container and can't tell which is this one. Nothing was changed.",
    "error": "The update didn't work. The helper's container log has the details.",
}


def update_state():
    """What the helper last said. 'helper' is false when it isn't installed or isn't running."""
    try:
        s = json.loads((db.UPDATES / "status.json").read_text()[:5000])
        alive = time.time() - float(s["seen"]) < (900 if s["state"] == "updating" else 120)
        latest, now_at = updater.version(s["latest"]), updater.version(__version__)
        return {"helper": alive, "busy": alive and s["state"] == "updating" or (db.UPDATES / "request").exists() and alive,
                "latest": s["latest"] if latest and latest > now_at else "", "checked": bool(s["checked"]),
                "problem": PROBLEMS.get(s["problem"], "")}
    except (OSError, ValueError, KeyError, TypeError):
        return {"helper": False, "busy": False, "latest": "", "checked": False, "problem": ""}


@app.get("/api/update")
@signed_in
def update_progress():
    return jsonify(version=__version__, **update_state())


@app.post("/api/update")
@signed_in
def update_now():
    """Makes a backup, then asks the helper. The helper decides what to install."""
    data = body()
    word = "check" if data.get("check") is True else "update"
    if word == "update":
        confirm_password(data)
    state = update_state()
    if not state["helper"]:
        raise Problem("The update helper is not running.")
    if state["busy"]:
        raise Problem("The update helper is already working.")
    if word == "update":
        if not state["latest"]:
            raise Problem("You already have the newest version.")
        db.backup()
    (db.UPDATES / "request").write_text(word)
    return jsonify(ok=True)


def backup_path(name):
    if not db.BACKUP_NAME.match(name) or not (db.BACKUPS / name).is_file():
        abort(404)
    return db.BACKUPS / name


@app.get("/api/backup/<name>")
@signed_in
def download_backup(name):
    return send_file(backup_path(name), as_attachment=True, download_name=name, mimetype="application/octet-stream")


@app.post("/api/restore")
@signed_in
def restore():
    data = request.form
    confirm_password(data)
    sent = request.files.get("file")
    temp = db.DATA / f"restore-{uuid.uuid4().hex}.tmp"
    try:
        if sent and sent.filename:
            sent.save(temp)
            path = temp
        else:
            path = backup_path(data.get("name", ""))
        con().close()
        g.pop("con")
        db.restore(path, str(data.get("backup_password") or "")[:500])
    except ValueError as exc:
        raise Problem(str(exc)) from exc
    finally:
        temp.unlink(missing_ok=True)
    return jsonify(ok=True)


@app.get("/api/export.csv")
@signed_in
def export():
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["date", "entry", "source", "type", "account", "cad", "usd", "note", "uploaded", "symbol", "units", "price", "average"])
    safe = lambda t: "'" + t if t[:1] in "=+-@" else t  # stop Excel running text as a formula
    for r in con().execute(
            "SELECT s.taken_at t, 'value' e, a.source, a.kind, a.name, s.cad, s.usd, '' note, s.uploaded_at u, '' sym, '' un, '' pr, '' av FROM snapshots s "
            "JOIN accounts a ON a.id = s.account_id WHERE a.user_id = ? UNION ALL "
            "SELECT m.happened_at, CASE WHEN m.cad > 0 THEN 'deposit' ELSE 'withdrawal' END, a.source, a.kind, a.name, m.cad, 0, m.note, '', '', '', '', '' "
            "FROM transfers m JOIN accounts a ON a.id = m.account_id WHERE a.user_id = ? UNION ALL "
            "SELECT v.taken_at, h.kind, a.source, a.kind, a.name, CASE h.currency WHEN 'cad' THEN v.value ELSE 0 END, "
            "CASE h.currency WHEN 'usd' THEN v.value ELSE 0 END, '', v.uploaded_at, h.symbol, v.units, v.price, v.average "
            "FROM holding_values v JOIN holdings h ON h.id = v.holding_id JOIN accounts a ON a.id = h.account_id "
            "WHERE a.user_id = ? ORDER BY 1", (g.user["id"],) * 3):
        w.writerow([r["t"], r["e"], safe(r["source"]), r["kind"], safe(r["name"]), f"{r['cad'] / 100:.2f}",
                    f"{r['usd'] / 100:.2f}", safe(r["note"]), r["u"], safe(r["sym"]), r["un"], r["pr"], r["av"]])
    return Response(out.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=myfolio.csv"})


@app.post("/api/demo")
def reset_demo():
    """Test version only: fill with invented data, or go back to first-time setup."""
    if not TEST:
        abort(404)
    if not g.user:
        raise Problem("Please sign in.", 401)
    for f in db.PENDING.glob("*.png"):
        f.unlink()
    if body().get("what") == "empty":
        con().execute("DELETE FROM users")
        con().execute("DELETE FROM settings")
    else:
        for table in ("accounts", "aliases", "uploads", "goals"):
            con().execute(f"DELETE FROM {table} WHERE user_id = ?", (g.user["id"],))
        demo.fill(con(), g.user["id"], FMT)
        saved = {**json.loads(g.user["prefs"]), "setup": "done"}
        con().execute("UPDATE users SET prefs = ? WHERE id = ?", (json.dumps(saved), g.user["id"]))
    con().commit()
    return jsonify(ok=True)


def nightly():
    """Makes a backup when one is due, once MyFolio has been set up."""
    while True:
        try:
            if db.backup_due(datetime.now()):
                c = db.connect()
                ready = c.execute("SELECT 1 FROM users").fetchone()
                c.close()
                if ready:
                    db.backup()
        except Exception:
            app.logger.exception("The automatic backup failed")
        time.sleep(600)


if os.environ.get("NIGHTLY", "1") == "1":
    threading.Thread(target=nightly, daemon=True).start()


# ---------- the page ----------

@app.get("/health")
def health():
    return "ok"


@app.get("/")
def page():
    return app.send_static_file("index.html")


@app.get("/manifest.webmanifest")
def manifest():
    return Response(json.dumps({
        "name": "MyFolio Test" if TEST else "MyFolio", "short_name": "MyFolio Test" if TEST else "MyFolio",
        "start_url": "/", "display": "standalone", "background_color": "#081622", "theme_color": "#102f4c",
        "icons": [{"src": f"/static/icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png"} for n in (192, 512)],
    }), mimetype="application/manifest+json")
