"""Uses invented numbers only. Never put real balances in this file."""
import io
import json
import os
import tempfile
import time
from datetime import datetime, timedelta

_tmp = tempfile.mkdtemp()
os.environ.update(DATA_DIR=_tmp + "/data", KEY_DIR=_tmp + "/keys", NIGHTLY="0", MODE="test", TZ="")

import pytest
from PIL import Image, ImageDraw, ImageFont

from app import db, main, reader, security, updater
from app.reader import Reading, Row, Word

REAL_READ = reader.read
BLANK = Image.new("RGB", (1170, 2532), "white")
PW = "correct horse battery"


# ---------- reading screenshots ----------

def words(*lines):
    out = []
    for top, left, line in lines:
        for t in line.split():
            out.append(Word(t, left, top, 18 * len(t), 30))
            left += 18 * len(t) + 14
    return out


def test_scotia():
    r = reader.read_scotia(words(
        (500, 90, "Investments (2)"), (700, 90, "First Home Savings Account - SSI (1111)"),
        (760, 90, "$1,000.50 CAD"), (820, 90, "$0.00 USD"), (950, 90, "Tax-Free Savings - SSI (2222)"),
        (1010, 90, "$20.00 CAD"), (1070, 90, "$5.00 USD"), (1300, 90, "Total:"), (1300, 830, "$1,020.50 CAD"),
        (1350, 910, "$5.00 USD")), BLANK)
    reader.check_total(r)
    assert [(x.number, x.kind, x.cad, x.usd) for x in r.rows] == [("1111", "FHSA", 100050, 0), ("2222", "TFSA", 2000, 500)]
    assert r.warnings == []


def test_misread_amount_and_missing_account_are_flagged():
    r = reader.read_scotia(words((500, 90, "Investments (2)"), (700, 90, "Registered Savings - SSI (1111)"),
                                 (760, 90, "$1,008.50 CAD"), (1300, 90, "Total:"), (1300, 830, "$1,020.50 CAD")), BLANK)
    reader.check_total(r)
    assert len(r.warnings) == 2


def test_sun_life_position_and_colour():
    im = BLANK.copy()
    im.paste((60, 130, 60), (830, 760, 920, 785))
    im.paste((190, 40, 40), (830, 960, 920, 985))
    r = reader.read_sun_life(words(
        (400, 350, "$150.00"), (450, 440, "as of Nov 9, 2026"), (600, 120, "Personal Investments"),
        (700, 880, "$100.00"), (735, 120, "FHSA Mutual Fund"), (757, 830, "8.98% (lyear)"),
        (900, 880, "$50.00"), (905, 120, "RRSP Mutual Fund (Sun"), (960, 120, "Services)"), (957, 830, "1.20% (1 year)")), im)
    reader.check_total(r)
    assert [(x.name, x.cad, x.reported) for x in r.rows] == [
        ("FHSA Mutual Fund", 10000, "+8.98% (1 year)"), ("RRSP Mutual Fund (Sun Services)", 5000, "-1.20% (1 year)")]
    assert r.screen_date == "2026-11-09" and r.warnings == []


@pytest.mark.parametrize("scale", [1, 0.5])
def test_real_ocr_when_name_sits_lower_than_amount(scale):
    im = Image.new("RGB", (1170, 1300), "#f7f7f7")
    d = ImageDraw.Draw(im)
    for x, y, size, line in ((60, 160, 44, "Sun Life"), (400, 390, 54, "$13,000.00 CAD"), (120, 620, 36, "Personal Investments"),
                             (120, 778, 30, "FHSA Mutual Fund"), (870, 750, 36, "$8,000.00"),
                             (120, 983, 30, "RRSP Mutual Fund"), (870, 955, 36, "$5,000.00")):
        d.text((x, y), line, font=ImageFont.load_default(size), fill="#222")
    buf = io.BytesIO()
    im.resize((int(1170 * scale), int(1300 * scale)), Image.LANCZOS).save(buf, "PNG")
    r = REAL_READ(reader.open_image(buf.getvalue())[0])
    assert [(x.name, x.cad) for x in r.rows] == [("FHSA Mutual Fund", 800000), ("RRSP Mutual Fund", 500000)]
    assert r.warnings == []


def test_only_the_four_picture_types_are_opened():
    im, good, bad = Image.new("RGB", (800, 800)), io.BytesIO(), io.BytesIO()
    im.save(good, "PNG")
    im.save(bad, "TIFF")
    assert reader.open_image(good.getvalue())[0].size == (800, 800)
    with pytest.raises(reader.ReadError, match="PNG, JPG, WEBP or HEIC"):
        reader.open_image(bad.getvalue())


def questrade(equity="$2,150.40", cash="$50.15", market="$2100.25", view="Combined in CAD", name="MY-TFSA", headline=None):
    return words((373, 87, name), (380, 462, "v"), (470, 73, "Total equity | Total P&L"), (580, 76, headline or equity),
                 (700, 74, "+12.50% past 6 months"), (704, 538, "«"), (697, 565, "Combined in CAD"), (1512, 76, "Account summary"),
                 (1517, 961, "See all"), (1654, 128, view), (1792, 76, "Total equity"), (1792, 587, "Cash"), (1846, 76, equity),
                 (1846, 586, cash), (1960, 78, "Market value"), (1960, 588, "Buying power"), (2014, 76, market), (2014, 586, "$49.00"),
                 (2128, 77, "Open P&L"), (2182, 77, "+$312.45"))


def test_questrade():
    w = questrade()
    assert reader.detect_broker(w) == "Questrade"
    r = reader.read_questrade(w, BLANK)
    reader.check_total(r)
    assert [(x.name, x.kind, x.cad, x.reported) for x in r.rows] == [("MY-TFSA", "TFSA", 215040, "+12.50% (past 6 months)")]
    assert r.total_cad == 215040 and r.warnings == []


@pytest.mark.parametrize("change, expect", [
    ({"equity": "$2,150.90"}, "add up"),                    # misread digit
    ({"view": "CAD"}, "Combined in CAD"),                   # only part of the account
    ({"name": "All accounts"}, "all your Questrade accounts"),
])
def test_questrade_warnings(change, expect):
    r = reader.read_questrade(questrade(**change), BLANK)
    reader.check_total(r)
    assert len(r.warnings) == 1 and expect in r.warnings[0]


def test_questrade_on_the_profit_tab_and_with_negative_cash():
    r = reader.read_questrade(questrade(headline="$312.45", cash="-$49.85", market="$2,200.25"), BLANK)
    reader.check_total(r)
    assert r.rows[0].cad == 215040 and r.warnings == []


def card(top, symbol, value, price, shares, gain, cur="USD"):
    return ((top, 104, symbol), (top, 780, f"{value} {cur}"), (top + 80, 104, "Last price"), (top + 80, 930, price),
            (top + 220, 104, shares), (top + 310, 104, "Open P&L"), (top + 310, 700, gain), (top + 400, 104, "Today's P&L"), (top + 400, 780, "-$0.62 (-0.18%)"))


def positions(*cards):
    return words((210, 87, "MY-TFSA v"), (385, 65, "Positions Orders Flows"), *(x for c in cards for x in c))


def test_positions():
    w = positions(card(540, "ABC", "$20000", "$200.00", "1 share @ avg $150.50", "+$49.50 (+32.89%)"),       # lost decimal point
                  card(1140, "S)", "$1,250.50", "$50.02", "25 shares @ avg $60.1234", "-$252.59 (-16.80%)"),
                  card(1740, "XY.TO", "$33.33", "$13.33", "2.5 shares @ avg $10.00", "+$8.33 (+33.30%)", "CAD"))
    assert reader.detect_broker(w) == "Questrade"
    r = reader.read_positions(w, BLANK)
    assert (r.rows[0].name, r.rows[0].kind, r.warnings) == ("MY-TFSA", "TFSA", [])
    assert [(h.symbol, h.currency, h.value, h.units, h.average) for h in r.holdings] == [
        ("ABC", "usd", 20000, "1", "150.50"), ("S", "usd", 125050, "25", "60.1234"), ("XY.TO", "cad", 3333, "2.5", "10.00")]


def test_positions_wrong_numbers_and_cut_off_cards_are_flagged():
    r = reader.read_positions(positions(card(540, "ABC", "$208.00", "$200.00", "1 share @ avg $150.50", "+$49.50 (+32.89%)"),
                                        card(1140, "DEF", "$100.00", "$100.00", "1 share @ avg $80.00", "+$49.50 (+1%)"),
                                        card(1740, "GHI", "$100.00", "$100.00", "", "")), BLANK)
    assert [h.symbol for h in r.holdings] == ["ABC", "DEF"]
    assert "ABC: the value" in r.warnings[0] and any("DEF: the average" in w for w in r.warnings) and "cut off" in r.warnings[-1]


# ---------- the app ----------

class Web:
    def __init__(self):
        self.c = main.app.test_client()

    def __call__(self, method, path, status=200, **data):
        r = self.c.open("/api/" + path, method=method, headers={"X-MyFolio": "1"}, json=data or ({} if method == "POST" else None))
        assert r.status_code == status, (path, r.status_code, r.text)
        return r.get_json()

    def account(self, source="Scotia", kind="FHSA", **k):
        return self("POST", "accounts", source=source, kind=kind, **k)["id"]

    def upload(self, taken="2026:11:10 14:00:00", pixel=0):
        im = Image.new("RGB", (40, 40), (pixel, 0, 0))
        exif = im.getexif()
        if taken:
            exif[306] = taken
        buf = io.BytesIO()
        im.save(buf, "PNG", exif=exif)
        r = self.c.post("/api/upload", headers={"X-MyFolio": "1"}, data={"shots": (io.BytesIO(buf.getvalue()), "a.png")})
        assert r.status_code == 200, r.text
        return self("GET", "upload/" + r.get_json()["ids"][0])

    def save(self, u, *choices, status=200, taken=None, **over):
        rows = [{**r, "account": c, **over} for r, c in zip(u["rows"], choices)]
        return self("POST", "upload/" + u["id"], status, source=u["source"], taken=taken or u["taken"], rows=rows)


@pytest.fixture
def web(monkeypatch):
    c = db.connect()
    c.execute("DELETE FROM users")
    c.execute("DELETE FROM settings")
    c.commit()
    c.close()
    db.use_time_zone()
    w = Web()
    w.code = w("POST", "setup", password=PW)["code"]
    w.rows = [Row("FHSA Fund", "1111", cad=10000, kind="FHSA")]
    monkeypatch.setattr(reader, "read", lambda im: Reading("Scotia", [Row(**vars(r)) for r in w.rows]))
    return w


def q(sql):
    c = db.connect()
    rows = [tuple(r) for r in c.execute(sql)]
    c.close()
    return rows


def test_database_and_backups_are_encrypted(web):
    web.account(source="Findable Bank Name")
    name = web("POST", "backup")["name"]
    for path in (db.FILE, db.BACKUPS / name):
        raw = path.read_bytes()
        assert not raw.startswith(b"SQLite") and b"Findable" not in raw
    assert db.KEY.stat().st_mode & 0o077 == 0 and db.DATA not in db.KEY.parents


def test_missing_key_is_never_replaced(web):
    key = db.KEY.read_text()
    db.KEY.unlink()
    try:
        with pytest.raises(RuntimeError, match="key is missing"):
            db.connect()
        assert not db.KEY.exists()
    finally:
        db.KEY.write_text(key)
        db.KEY.chmod(0o600)


def test_setup_only_once_and_needs_long_password(web):
    Web()("POST", "setup", 409, password=PW)
    Web()("POST", "setup", 400, password="short")


def test_everything_needs_sign_in(web):
    u = web.upload()
    out = Web()
    for method, path in (("GET", "upload/" + u["id"]), ("GET", "shot/" + u["id"] + "/0"), ("POST", "holdings"), ("POST", "holdings/1"), ("DELETE", "holding-values/1"), ("GET", "export.csv"), ("POST", "accounts"),
                         ("POST", "backup"), ("POST", "values"), ("DELETE", "values/1"), ("POST", "prefs"), ("POST", "demo"),
                         ("GET", "backup/x"), ("POST", "restore"), ("POST", "2fa/start"), ("POST", "recovery"), ("POST", "forget"), ("POST", "settings"), ("POST", "backup-password"), ("GET", "update"), ("POST", "update")):
        out(method, path, 401)
    assert out("GET", "state") == {"signedIn": False, "setup": False, "test": True}


def test_other_sites_cannot_act_for_you(web):
    assert web.c.post("/api/backup", json={}).status_code == 403
    assert web.c.post("/api/backup", json={}, headers={"X-MyFolio": "1", "Origin": "http://evil.example"}).status_code == 403


def test_another_user_sees_and_changes_nothing(web):
    aid = web.account()
    vid = web("POST", "values", t="2026-11-01T10:00", rows=[{"account": aid, "v": "5"}])["ids"][0]
    c = db.connect()
    uid = c.execute("INSERT INTO users (name, password, recovery, created_at) VALUES ('second','x','x','x')").lastrowid
    c.execute("INSERT INTO sessions VALUES (?,?,?,?,?)", (main.hashed("tok"), uid, "x", time.time(), time.time()))
    c.commit()
    c.close()
    two = Web()
    two.c.set_cookie(main.COOKIE, "tok")
    assert two("GET", "state")["accounts"] == []
    two("DELETE", f"values/{vid}", 404)
    two("DELETE", f"accounts/{aid}", 404)
    two("POST", f"accounts/{aid}", 404, name="x", kind="FHSA", source="x")
    two("POST", "values", 404, t="2026-11-02T10:00", rows=[{"account": aid, "v": "5"}])
    hid = web("POST", "holdings", account=aid, symbol="A", kind="stock", cur="usd", v="5", t="2026-11-01T10:00")
    two("POST", f"holdings/{hid['holding']}", 404, symbol="x", kind="stock")
    two("DELETE", f"holdings/{hid['holding']}", 404)
    two("DELETE", f"holding-values/{hid['id']}", 404)
    two("POST", "holdings", 404, account=aid, symbol="B", kind="stock", cur="usd", v="5", t="2026-11-01T10:00")
    two("POST", "goals", 404, name="g", target="5", scope=[aid])
    two("POST", "accounts/show", ids=[aid])
    assert q("SELECT count(*), max(shown) FROM accounts") == [(1, 1)]


def test_login_locks_after_five_failures(web):
    w = Web()
    for _ in range(5):
        w("POST", "login", 403, password="nope")
    w("POST", "login", 429, password=PW)


def test_two_step_and_recovery(web, monkeypatch):
    s = web("POST", "2fa/start")["secret"]
    web("POST", "2fa/confirm", 400, secret=s, otp="000")
    step = int(time.time() // 30)
    web("POST", "2fa/confirm", secret=s, otp=security.totp(s, step - 1))
    w = Web()
    assert w("POST", "login", password=PW) == {"need": "otp"}
    w("POST", "login", 403, password=PW, otp=security.totp(s, step - 1))  # already used
    w("POST", "login", password=PW, otp=security.totp(s, step))
    assert w("GET", "state")["twofa"] is True
    w2 = Web()
    w2("POST", "recover", 403, code="AAAA-BBBB", password=PW + "2")
    new = w2("POST", "recover", code=web.code.lower().replace("-", " "), password=PW + "2")["code"]
    assert new != web.code and w2("GET", "state")["twofa"] is False
    assert web("GET", "state")["signedIn"] is False                       # old devices are signed out
    Web()("POST", "recover", 403, code=web.code, password=PW)             # old code is dead
    Web()("POST", "login", password=PW + "2")


def test_totp_matches_the_standard():
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert [security.totp(secret, t // 30) for t in (59, 1111111109, 20000000000)] == ["287082", "081804", "353130"]


def test_new_name_asks_then_is_learned(web):
    u = web.upload()
    assert (u["rows"][0]["sure"], u["rows"][0]["account"], u["taken"]) == ("new", None, "2026-11-10T14:00:00")
    web.save(u, None, status=400)
    assert q("SELECT count(*) FROM accounts") == [(0,)]
    web.save(u, "new")
    assert not list(db.PENDING.glob(u["id"] + "*"))
    u = web.upload("2026:11:11 14:00:00", 1)
    assert u["rows"][0]["sure"] == "known"
    web.save(u, u["rows"][0]["account"])
    assert [(a["seen"], a["hits"]) for a in web("GET", "state")["learned"]] == [("FHSA Fund (1111)", 2)]


def test_learning_follows_a_correction_and_can_be_forgotten(web):
    web.save(web.upload(), "new")
    b = web.account(kind="FHSA", name="Second")
    u = web.upload("2026:11:12 09:00:00", 2)
    assert u["rows"][0]["account"] != b
    web.save(u, b)
    u = web.upload("2026:11:13 09:00:00", 3)
    assert (u["rows"][0]["account"], u["rows"][0]["sure"]) == (b, "known")
    a = web("GET", "state")["learned"][0]
    web("POST", "forget", source=a["source"], key=a["key"])
    assert web("GET", "upload/" + u["id"])["rows"][0]["sure"] != "known"


def test_first_upload_guesses_the_only_matching_account(web):
    aid = web.account()
    web.account(kind="RRSP")
    r = web.upload()["rows"][0]
    assert (r["account"], r["sure"]) == (aid, "guess")


def test_slightly_misread_name_is_a_guess_not_certain(web):
    web.rows = [Row("RESP Mutual Fund", cad=1, kind="RESP")]
    web.save(web.upload(), "new")
    web.rows = [Row("RESP Mutua1 Fund", cad=1, kind="Other")]
    assert web.upload("2026:11:12 09:00:00", 2)["rows"][0]["sure"] == "guess"


def test_a_bad_row_saves_nothing(web):
    aid = web.account()
    web.rows = [Row("A", "1", cad=100, kind="FHSA"), Row("B", "2", cad=100, kind="RRSP")]
    u = web.upload()
    web.save(u, aid, aid, status=400)
    web.save(u, aid, "new", status=400, cad="12.345")
    web.save(u, aid, "new", status=400, taken="nonsense")
    assert q("SELECT (SELECT count(*) FROM snapshots), (SELECT count(*) FROM aliases), (SELECT count(*) FROM accounts)") == [(0, 0, 1)]
    web.save(u, aid, "skip")
    assert q("SELECT count(*) FROM snapshots") == [(1,)]


def test_same_time_twice_and_future_dates_are_refused(web):
    aid = web.account()
    row = [{"account": aid, "v": "5"}]
    web("POST", "values", t="2026-11-01T10:00", rows=row)
    web("POST", "values", 400, t="2026-11-01T10:00", rows=row)
    web("POST", "values", 400, t="2099-01-01T10:00", rows=row)


def test_duplicate_screenshot_is_pointed_out(web):
    web.save(web.upload(), "new")
    assert web.upload()["before"]


def test_transfers_goals_edit_merge_delete(web):
    a, b = web.account(), web.account(kind="RRSP")
    web("POST", "transfers", account=a, v="50", out=True, t="2026-11-01T10:00", note="n")
    web("POST", "transfers", 400, account=a, v="0", t="2026-11-01T10:00")
    web("POST", "goals", name="Home", target="30,000", scope=[a])
    web("POST", "values", t="2026-11-01T10:00", rows=[{"account": b, "v": "7"}])
    web("POST", f"accounts/{b}", 400, name="Scotia FHSA", kind="RRSP", source="Scotia")
    web("POST", f"accounts/{b}/merge", into=a)
    s = web("GET", "state")
    assert len(s["accounts"]) == 1 and s["accounts"][0]["m"][0]["v"] == -50 and s["accounts"][0]["p"][0]["v"] == 7
    assert s["goals"][0]["target"] == 30000
    web("DELETE", f"accounts/{a}")
    assert q("SELECT (SELECT count(*) FROM snapshots), (SELECT count(*) FROM transfers)") == [(0, 0)]


class Stocks:
    """Stands in for the reader: each upload gives the next reading in the list."""

    def __init__(self, web, monkeypatch):
        self.web, self.queue = web, []
        monkeypatch.setattr(reader, "read", lambda im: self.queue.pop(0))

    def home(self, market=700.0, gain=70.0):
        r = Reading("Questrade", [Row("MY-TFSA", cad=int(market * 100) + 1000, kind="TFSA")])
        r.market, r.profit = int(market * 100), int(gain * 100)
        return r

    def tab(self, *rows, warnings=()):
        return Reading("Questrade", [Row("MY-TFSA", kind="TFSA")], screen="positions", warnings=list(warnings),
                       holdings=[reader.Holding(s, "usd", int(v * 100), str(u), "1", str(a)) for s, v, u, a in rows])

    def send(self, *readings, minute=0):
        self.queue = list(readings)
        files = []
        for i in range(len(readings)):
            im = Image.new("RGB", (40, 40), (i, minute, 0))
            exif = im.getexif()
            exif[306] = f"2026:11:10 14:{minute + i:02d}:00"
            buf = io.BytesIO()
            im.save(buf, "PNG", exif=exif)
            files.append((io.BytesIO(buf.getvalue()), f"{i}.png"))
        r = self.web.c.post("/api/upload", headers={"X-MyFolio": "1"}, data={"shots": files})
        assert r.status_code == 200, r.text
        return r.get_json()["ids"]

    def get(self, uid):
        return self.web("GET", "upload/" + uid)

    def save(self, up, account=None, status=200, sold=(), **over):
        return self.web("POST", "upload/" + up["id"], status, source="Questrade", taken=up["taken"], sold=list(sold),
                        rows=[{**up["rows"][0], "account": account or up["rows"][0]["account"]}],
                        holdings=[{**h, **over} for h in up["holdings"]])


# 500 USD worth, 50 USD profit; the account screen says 700 CAD and 70 CAD profit, so 1.4 CAD per USD.
FIRST = (("AAA", 200.0, 2, 80), ("BBB", 100.0, 1, 90))
SECOND = (("BBB", 100.0, 1, 90), ("CCC", 200.0, 4, 50))


def test_stocks_from_several_screenshots(web, monkeypatch):
    s = Stocks(web, monkeypatch)
    ids = s.send(s.home(), s.tab(*FIRST, warnings=["1 stock is cut off at the edge."]), s.tab(*SECOND))
    assert len(ids) == 2                                      # the account, then its stocks together
    web.save(s.get(ids[0]), "new")
    u = s.get(ids[1])
    assert [h["symbol"] for h in u["holdings"]] == ["AAA", "BBB", "CCC"]
    assert (u["pictures"], u["warnings"], u["rows"][0]["sure"], u["check"], u["rate"]) == (2, [], "known", "complete", 1.4)
    assert web.c.get(f"/api/shot/{u['id']}/1").status_code == 200 and web.c.get(f"/api/shot/{u['id']}/2").status_code == 404
    s.save(u)
    a = web("GET", "state")["accounts"][0]
    assert [(h["symbol"], h["p"][0]["v"], h["p"][0]["rate"], h["on"]) for h in a["h"]] == [
        ("AAA", 200, 1.4, False), ("BBB", 100, 1.4, False), ("CCC", 200, 1.4, False)]
    assert len(a["p"]) == 1 and a["p"][0]["v"] == 710         # stocks never change the account total
    assert not [f for i in ids for f in db.PENDING.glob(i + "*")]


def test_missing_stock_is_noticed_and_sold_is_recorded(web, monkeypatch):
    s = Stocks(web, monkeypatch)
    for uid in s.send(s.home(), s.tab(*FIRST, *SECOND[1:])):
        u = s.get(uid)
        s.save(u) if u["screen"] == "positions" else web.save(u, "new")
    ids = s.send(s.home(), s.tab(*FIRST), minute=20)          # CCC is missing, the total is not
    web.save(s.get(ids[0]), s.get(ids[0])["rows"][0]["account"])
    u = s.get(ids[1])
    assert (u["check"], u["rate"]) == ("incomplete", None)
    ccc = next(h["id"] for h in web("GET", "state")["accounts"][0]["h"] if h["symbol"] == "CCC")
    s.save(u, sold=[ccc])
    h = {h["symbol"]: h["p"] for h in web("GET", "state")["accounts"][0]["h"]}
    assert (h["CCC"][-1]["v"], h["CCC"][-1]["u"]) == (0, "0") and h["AAA"][-1]["rate"] is None


def test_stocks_uploaded_later_use_the_saved_account_screen(web, monkeypatch):
    s = Stocks(web, monkeypatch)
    web.save(s.get(s.send(s.home())[0]), "new")
    assert s.get(s.send(s.tab(*FIRST, *SECOND[1:]), minute=30)[0])["check"] == "complete"


def test_bad_stock_row_saves_nothing(web, monkeypatch):
    s = Stocks(web, monkeypatch)
    u = s.get(s.send(s.tab(*FIRST))[0])
    s.save(u, "new", 400, v="abc")
    s.save(u, "new", 400, symbol="SAME")
    s.save(u, "new", 400, u="-3")
    assert q("SELECT (SELECT count(*) FROM accounts), (SELECT count(*) FROM holdings), (SELECT count(*) FROM holding_values)") == [(0, 0, 0)]


def test_typed_funds_edit_delete_merge(web):
    a, b = web.account("Sun Life"), web.account("Sun Life", "RRSP")
    fund = dict(account=a, symbol="Growth Fund", kind="fund", cur="cad", t="2026-11-01T10:00")
    r = web("POST", "holdings", **fund, u="10.5", price="20")
    web("POST", "holdings", 400, **fund, v="5")                # same time twice
    web("POST", "holdings", 400, **{**fund, "t": "2026-11-02T10:00"})
    web("POST", "holdings", **{**fund, "account": b, "t": "2026-11-03T10:00"}, v="300")
    web("POST", f"accounts/{b}/merge", into=a)
    h = web("GET", "state")["accounts"][0]["h"]
    assert len(h) == 1 and [(p["v"], p["rate"]) for p in h[0]["p"]] == [(210, 1), (300, 1)]
    web("POST", f"holdings/{r['holding']}", symbol="Renamed", kind="fund")
    assert "Renamed,10.5,20" in web.c.get("/api/export.csv").text
    web("DELETE", f"holding-values/{r['id']}")
    web("DELETE", f"holdings/{r['holding']}")
    assert q("SELECT count(*) FROM holding_values") == [(0,)]


def test_older_database_is_upgraded(web):
    web.account(name="Kept")
    c = db.connect()
    c.executescript("DROP TABLE holding_values; DROP TABLE holdings; ALTER TABLE snapshots DROP COLUMN market; ALTER TABLE snapshots DROP COLUMN profit;")
    c.close()
    db.init()
    web("POST", "values", t="2026-11-01T10:00", rows=[{"account": web("GET", "state")["accounts"][0]["id"], "v": "7"}])
    assert web("GET", "state")["accounts"][0]["name"] == "Kept"


def test_backup_and_restore(web):
    web.account(name="Before")
    name = web("POST", "backup")["name"]
    data = web.c.get("/api/backup/" + name).data
    web.account(kind="RRSP", name="After")
    send = lambda **d: web.c.post("/api/restore", headers={"X-MyFolio": "1"}, data=d)
    assert send(password="wrong", name=name).status_code == 403
    assert send(password=PW, file=(io.BytesIO(b"not a backup" * 500), "x.db")).status_code == 400
    assert send(password=PW, name="../keys/database.key").status_code == 404
    assert send(password=PW, file=(io.BytesIO(data), "x.db")).status_code == 200
    assert web("GET", "state")["signedIn"] is False
    web("POST", "login", password=PW)
    s = web("GET", "state")
    assert [a["name"] for a in s["accounts"]] == ["Before"]
    assert any("beforerestore" in b["name"] for b in s["backups"])
    assert not list(db.DATA.glob("*.tmp"))


@pytest.fixture
def no_backups():
    for p in db.BACKUPS.iterdir():
        p.unlink()


def old_backup(at, tag=""):
    p = db.BACKUPS / f"myfolio-{at:%Y%m%d-%H%M%S}{tag}.enc.db"
    p.write_bytes(b"x")
    return p


def test_backup_password_opens_on_another_server(web, no_backups, monkeypatch, tmp_path):
    secret = "it's a \"backup\" pässword; --"
    web.account(name="Moved")
    web("POST", "backup-password", 403, password="wrong", new=secret)
    web("POST", "backup-password", 400, password=PW, new="short")
    name = web("POST", "backup-password", password=PW, new=secret)["name"]
    assert name.endswith("-password.enc.db") and web("GET", "state")["backupPassword"] is True
    assert secret not in web.c.get("/api/state").text
    data = web.c.get("/api/backup/" + name).data
    assert b"Moved" not in data and not data.startswith(b"SQLite")

    # A new server, with its own key and no password saved.
    for part in ("backups", "pending"):
        (tmp_path / part).mkdir()
    for key, path in (("FILE", "new.db"), ("KEY", "new.key"), ("BACKUPS", "backups"), ("PENDING", "pending")):
        monkeypatch.setattr(db, key, tmp_path / path)
    db.init()
    new = Web()
    new("POST", "setup", password=PW + " two")
    send = lambda **d: new.c.post("/api/restore", headers={"X-MyFolio": "1"}, data={"password": PW + " two", "file": (io.BytesIO(data), "x.db"), **d})
    assert "enter it" in send().get_json()["error"]
    assert "doesn't open" in send(backup_password="something else").get_json()["error"]
    assert send(backup_password=secret).status_code == 200
    new("POST", "login", password=PW)
    s = new("GET", "state")
    assert [a["name"] for a in s["accounts"]] == ["Moved"] and s["backupPassword"] is True


def test_key_file_backups_still_open_after_a_password_is_set(web, no_backups):
    web.account(name="Before")
    old = web("POST", "backup")["name"]
    web("POST", "settings", every="daily", keep="0", tz="Europe/London")
    web("POST", "backup-password", password=PW, new="a long backup password")
    send = lambda name: web.c.post("/api/restore", headers={"X-MyFolio": "1"}, data={"password": PW, "name": name})
    assert send(old).status_code == 200
    web("POST", "login", password=PW)
    s = web("GET", "state")   # the restore must not switch the settings back
    assert (s["every"], s["keep"], s["tz"], s["backupPassword"]) == ("daily", "0", "Europe/London", True)
    newest = next(b["name"] for b in s["backups"] if "password" in b["name"])
    assert send(newest).status_code == 200                 # the saved password is used
    web("POST", "login", password=PW)
    web("POST", "backup-password", password=PW, new="")
    assert web("GET", "state")["backupPassword"] is False


@pytest.mark.parametrize("every, days", [("daily", 1), ("weekly", 7), ("monthly", 30)])
def test_when_a_backup_is_due(web, no_backups, every, days):
    at = datetime(2026, 11, 20, 3)
    assert db.backup_due(at) and not db.backup_due(at.replace(hour=1))
    web("POST", "settings", every=every)
    old_backup(at - timedelta(days=days - 1))
    assert not db.backup_due(at)
    assert db.backup_due(at + timedelta(days=1))
    old_backup(at, "-beforerestore")                       # doesn't count as the regular one
    assert db.backup_due(at + timedelta(days=1))


def test_old_backups_are_deleted_but_never_the_newest(web, no_backups):
    at = datetime(2026, 11, 20, 3)
    old, edge, mid = (old_backup(at - timedelta(days=d), t) for d, t in ((400, ""), (365, "-password"), (40, "-beforerestore")))
    web("POST", "settings", keep="0")
    db.clean_up(at)
    assert old.exists()
    web("POST", "settings", keep="365")
    db.clean_up(at)
    assert not old.exists() and edge.exists() and mid.exists()
    web("POST", "settings", keep="31")
    db.clean_up(at)
    assert [p.name for p in db.backups()] == [mid.name]    # too old, but the only one left


def test_backups_stay_in_order_when_the_time_zone_changes(web, no_backups):
    web("POST", "settings", tz="Asia/Tokyo")
    first = web("POST", "backup")["name"]
    time.sleep(1.1)
    web("POST", "settings", tz="America/Halifax")
    second = web("POST", "backup")["name"]
    s = web("GET", "state")
    assert [b["name"] for b in s["backups"]] == [second, first]
    assert abs(datetime.fromisoformat(s["backups"][0]["t"]) - datetime.fromisoformat(s["now"])) < timedelta(minutes=1)


def helper_says(**k):
    updater.tell({"state": "idle", "latest": "", "checked": 1, "problem": "", "updated": ""} | k)


def test_update_button(web, no_backups, monkeypatch):
    monkeypatch.setattr(updater, "SHARED", db.UPDATES)
    for p in db.UPDATES.iterdir():
        p.unlink()
    assert web("GET", "state")["update"]["helper"] is False
    web("POST", "update", 400, password=PW)
    helper_says(latest=main.__version__)
    assert web("GET", "state")["update"]["latest"] == ""
    web("POST", "update", 400, password=PW)                # already the newest
    helper_says(latest="99.0.0")
    u = web("GET", "update")
    assert (u["helper"], u["busy"], u["latest"], u["version"]) == (True, False, "99.0.0", main.__version__)
    web("POST", "update", 403, password="wrong")
    assert not db.backups() and updater.asked() is None
    web("POST", "update", password=PW)
    assert len(db.backups()) == 1 and web("GET", "update")["busy"] is True
    web("POST", "update", 400, password=PW)                # not twice
    assert updater.asked() == "update" and updater.asked() is None
    web("POST", "update", check=True)
    assert updater.asked() == "check"
    helper_says(latest="99.0.0", problem="unhealthy")
    assert "old one was put back" in web("GET", "update")["problem"]
    helper_says(latest="<b>99</b>", problem="<script>")
    u = web("GET", "update")
    assert (u["latest"], u["problem"]) == ("", "")
    monkeypatch.setattr(time, "time", lambda real=time.time: real() + 300)
    assert web("GET", "update")["helper"] is False         # it stopped


def test_helper_ignores_everything_but_two_words(monkeypatch, tmp_path):
    monkeypatch.setattr(updater, "SHARED", tmp_path)
    secret = tmp_path / "secret"
    secret.write_text("update")
    for text in ("update evil/image:1", "UPDATE", "", "x" * 10000):
        (tmp_path / "request").write_text(text)
        assert updater.asked() is None
    (tmp_path / "request").symlink_to(secret)
    assert updater.asked() is None and not (tmp_path / "request").is_symlink()
    (tmp_path / "request").mkdir()
    assert updater.asked() is None and updater.asked() is None
    (tmp_path / "status.part").symlink_to(secret)
    updater.tell({"state": "idle"})
    assert secret.read_text() == "update"                  # links are not followed
    assert updater.version("1.10.0") > updater.version("1.9.9") and updater.version("1.0") is None and updater.version("v1.2.3-rc1") is None


def test_time_zone_and_settings(web, monkeypatch):
    monkeypatch.setattr(db, "START_ZONE", "Etc/UTC")
    assert web("GET", "state")["tz"] == ""                 # so the page sends the device's zone
    web("POST", "settings", tz="Asia/Tokyo")
    s = web("GET", "state")
    assert s["tz"] == "Asia/Tokyo" and abs(datetime.fromisoformat(s["now"]) - datetime.utcnow() - timedelta(hours=9)) < timedelta(minutes=1)
    for bad in ({"tz": "../etc/passwd"}, {"every": "hourly"}, {"keep": "5"}, {"backup_password": "x"}, {"keep": 31}, {"keep": ["31"]}, {}):
        web("POST", "settings", 400, **bad)
    monkeypatch.setattr(db, "START_ZONE", "Europe/Paris")
    c = db.connect()
    c.execute("DELETE FROM settings")
    c.commit()
    c.close()
    assert web("GET", "state")["tz"] == "Europe/Paris"


def test_preferences_are_checked(web):
    web("POST", "prefs", accent="violet", step="250")
    web("POST", "prefs", 400, accent="url(x)")
    web("POST", "prefs", 400, step="0")
    p = web("GET", "state")["prefs"]
    assert (p["accent"], p["step"]) == ("violet", "250")


def test_demo_reset_and_export(web):
    web.account(source="=cmd", name="=evil()")
    web("POST", "values", t="2026-11-01T10:00", rows=[{"account": web("GET", "state")["accounts"][0]["id"], "v": "7"}])
    assert "'=evil()" in web.c.get("/api/export.csv").text
    web("POST", "demo")
    web("POST", "demo")
    s = web("GET", "state")
    assert len(s["accounts"]) == 6 and all(len(a["p"]) == 26 for a in s["accounts"]) and len(s["goals"]) == 2
    web("POST", "demo", what="empty")
    assert Web()("GET", "state")["setup"] is True


def test_demo_does_not_exist_in_the_real_version(web, monkeypatch):
    monkeypatch.setattr(main, "TEST", False)
    web("POST", "demo", 404)


def test_page_has_no_outside_links():
    c = main.app.test_client()
    r = c.get("/")
    assert "default-src 'none'" in r.headers["Content-Security-Policy"]
    for name in ("index.html", "app.css", "app.js"):
        # The changelog is a link the person can click. Nothing is loaded from it.
        text = c.get("/static/" + name).text.replace("http://www.w3.org/2000/svg", "").replace('href="https://github.com/NNVSEK/MyFolio/blob/main/CHANGELOG.md"', "")
        assert "http://" not in text and "https://" not in text and "//cdn" not in text
    assert json.loads(c.get("/manifest.webmanifest").text)["name"] == "MyFolio Test"
