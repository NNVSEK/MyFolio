"""Invented data for testing. Only reachable when MODE=test."""
import random
from datetime import datetime, timedelta

ACCOUNTS = [
    # source, type, first value, weekly growth, weekly noise, deposits {week: dollars}
    ("Scotia", "FHSA", 6200, .0042, .013, {6: 1000, 18: 1000}),
    ("Scotia", "RRSP", 14800, .0028, .011, {10: 2000}),
    ("Sun Life", "FHSA", 9100, .0034, .009, {3: 1500, 16: 1500}),
    ("Sun Life", "RESP", 3900, .0031, .010, {8: 500, 20: 500}),
    ("Sun Life", "TFSA", 2450, -.0024, .012, {14: -300}),
    ("Questrade", "TFSA", 0, 0, 0, {12: 1120}),  # worth whatever its stocks are worth
]
# symbol, currency, shares, first price, weekly growth, weekly noise, shares bought {week: count}
STOCKS = [("AAA", "usd", 12, 88.0, .010, .045, {}), ("BBB", "usd", 30, 41.5, -.004, .050, {}),
          ("CCC", "usd", 8, 205.0, .006, .030, {12: 4}), ("DDD", "cad", 45, 33.0, .004, .012, {})]
RATE = 1.4
SEEN = {0: ("#1001", "First Home Savings Account - SSI (1001)"), 1: ("#1002", "Registered Savings - SSI (1002)"),
        2: ("fhsa mutual fund", "FHSA Mutual Fund"), 3: ("resp mutual fund", "RESP Mutual Fund")}
WEEKS = 26


def fill(con, uid, fmt):
    rnd = random.Random(7)
    end = datetime.now().replace(hour=8, minute=0, second=0, microsecond=0) - timedelta(days=1)
    start = end - timedelta(weeks=WEEKS - 1)
    ids = []
    for i, (source, kind, value, growth, noise, moves) in enumerate(ACCOUNTS):
        aid = con.execute("INSERT INTO accounts (user_id, source, kind, name, colour, created_at) VALUES (?,?,?,?,?,?)",
                          (uid, source, kind, f"{source} {kind}", i, start.strftime(fmt))).lastrowid
        ids.append(aid)
        stocks = []
        for n, (symbol, cur, shares, price, up, shake, buys) in enumerate(STOCKS if source == "Questrade" else []):
            hid = con.execute("INSERT INTO holdings (account_id, symbol, kind, currency, colour) VALUES (?,?,?,?,?)",
                              (aid, symbol, "stock" if n < 3 else "fund", cur, n)).lastrowid
            stocks.append({"id": hid, "cur": cur, "shares": shares, "price": price, "average": price * .9, "up": up, "shake": shake, "buys": buys})
        for week in range(WEEKS):
            at = start + timedelta(weeks=week, minutes=i)
            if week:
                value *= 1 + growth + (rnd.random() - .5) * 2 * noise - (.009 if 4 < week < 9 else 0)
                if week in moves:
                    value += moves[week]
                    con.execute("INSERT INTO transfers (account_id, happened_at, cad) VALUES (?,?,?)",
                                (aid, (at - timedelta(days=2)).strftime(fmt), moves[week] * 100))
            stamp = at.strftime(fmt)
            if stocks:
                value = 25
                for s in stocks:
                    if week:
                        s["price"] *= 1 + s["up"] + (rnd.random() - .5) * 2 * s["shake"]
                    more = s["buys"].get(week, 0)
                    s["average"] = (s["average"] * s["shares"] + s["price"] * more) / (s["shares"] + more)
                    s["shares"] += more
                    rate = RATE if s["cur"] == "usd" else 1.0
                    worth = round(s["shares"] * round(s["price"], 2), 2)
                    value += worth * rate
                    con.execute("INSERT INTO holding_values (holding_id, how, taken_at, uploaded_at, value, units, price, average, rate) "
                                "VALUES (?,?,?,?,?,?,?,?,?)", (s["id"], "screenshot", stamp, stamp, round(worth * 100), str(s["shares"]),
                                                               f"{s['price']:.2f}", f"{s['average']:.4f}", rate))
            con.execute("INSERT INTO snapshots (account_id, how, taken_at, uploaded_at, cad) VALUES (?,?,?,?,?)",
                        (aid, "screenshot", stamp, stamp, round(value * 100)))
        if i in SEEN:
            con.execute("INSERT INTO aliases VALUES (?,?,?,?,?,?)", (uid, source, *SEEN[i], aid, 3))
    con.execute("INSERT INTO goals (user_id, name, target, scope) VALUES (?,?,?,?)",
                (uid, "First home fund", 3_000_000, f"{ids[0]},{ids[2]}"))
    con.execute("INSERT INTO goals (user_id, name, target) VALUES (?,?,?)", (uid, "Reach $60,000", 6_000_000))
