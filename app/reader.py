"""Reads a broker screenshot offline: image -> words with positions -> account rows.

Amounts are matched to accounts by their position on screen, because OCR text
order is not reliable. All money is handled in integer cents.
"""
import csv
import io
import re
import subprocess
from dataclasses import asdict, dataclass, field
from datetime import datetime
from decimal import Decimal

import pillow_heif
from PIL import Image, ImageOps, UnidentifiedImageError

pillow_heif.register_heif_opener()
Image.MAX_IMAGE_PIXELS = 40_000_000
ALLOWED_FORMATS = ("PNG", "JPEG", "WEBP", "HEIF")

MONEY = re.compile(r"^\$?(\d{1,3}(?:,\d{3})+|\d+)\.(\d{2})$")
MONTHS = "Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec"


class ReadError(Exception):
    """A problem worth showing to the user as is."""


@dataclass
class Word:
    text: str
    left: int
    top: int
    width: int
    height: int

    @property
    def right(self):
        return self.left + self.width

    @property
    def mid(self):
        return self.top + self.height / 2


@dataclass
class Row:
    name: str
    number: str = ""          # last digits shown by the broker, if any
    cad: int = 0
    usd: int = 0
    reported: str = ""        # the broker's own return, e.g. "+8.98% (1 year)"
    kind: str = ""


@dataclass
class Holding:
    """One stock or fund. Money is in cents of its own currency."""
    symbol: str
    currency: str = "usd"
    value: int = 0
    units: str = ""           # exact decimal text, e.g. "2.5"
    price: str = ""
    average: str = ""


@dataclass
class Reading:
    broker: str
    rows: list = field(default_factory=list)
    screen: str = "accounts"  # or "positions": the stocks inside the one account in rows
    holdings: list = field(default_factory=list)
    market: int | None = None  # Questrade: value and profit of all stocks together, in CAD
    profit: int | None = None
    total_cad: int | None = None
    total_usd: int | None = None
    screen_date: str = ""     # "as of" date printed on the screen
    warnings: list = field(default_factory=list)

    def as_dict(self):
        return asdict(self)


# ---------- image and OCR ----------

def open_image(data):
    """Returns (RGB image, capture time or None)."""
    try:
        try:
            im = Image.open(io.BytesIO(data), formats=ALLOWED_FORMATS)  # no other decoder ever runs
        except UnidentifiedImageError as exc:
            raise ReadError("This is not a PNG, JPG, WEBP or HEIC picture.") from exc
        taken = _capture_time(im)
        im = ImageOps.exif_transpose(im).convert("RGB")
        # Photos can be huge and small images read badly, so bring both into a good range.
        if max(im.size) > 3200:
            im.thumbnail((3200, 3200))
        elif im.width < 700:
            im = im.resize((im.width * 2, im.height * 2))
    except ReadError:
        raise
    except Exception as exc:
        raise ReadError("This file could not be opened as an image.") from exc
    return im, taken


def _capture_time(im):
    try:
        exif = im.getexif()
        raw = exif.get_ifd(0x8769).get(36867) or exif.get(306)
        return datetime.strptime(str(raw).strip("\x00 "), "%Y:%m:%d %H:%M:%S") if raw else None
    except Exception:
        return None


def ocr_words(im, mode=11):
    buf = io.BytesIO()
    im.save(buf, "PNG")
    try:
        out = subprocess.run(
            ["tesseract", "-", "-", "-l", "eng", "--psm", str(mode), "tsv"],
            input=buf.getvalue(), capture_output=True, timeout=90, check=True,
        ).stdout.decode("utf-8", "replace")
    except (subprocess.SubprocessError, OSError) as exc:
        raise ReadError("The text reader failed on this image.") from exc
    words = []
    for r in csv.DictReader(io.StringIO(out), delimiter="\t", quoting=csv.QUOTE_NONE):
        text = (r.get("text") or "").strip()
        if text and float(r["conf"]) >= 0:
            words.append(Word(text, *(int(r[k]) for k in ("left", "top", "width", "height"))))
    return words


def group_lines(words):
    """Groups words that share a line on screen, whatever block OCR put them in."""
    lines = []
    for w in sorted(words, key=lambda w: w.mid):
        for line in reversed(lines[-3:]):
            ref = line[0]
            if abs(w.mid - ref.mid) < 0.5 * min(max(w.height, 20), max(ref.height, 20)):
                line.append(w)
                break
        else:
            lines.append([w])
    return [sorted(line, key=lambda w: w.left) for line in lines]


def text_of(words):
    return " ".join(w.text for w in words)


def cents(text):
    m = MONEY.match(text.strip().lstrip("$ "))
    return int(m[1].replace(",", "")) * 100 + int(m[2]) if m else None


def guess_kind(name):
    n = name.lower()
    for kind, pattern in (
        ("FHSA", r"fhsa|first home"), ("RESP", r"resp\b|education"),
        ("TFSA", r"tfsa|tax[- ]?free"), ("RRSP", r"rrsp|registered (retirement )?savings"),
    ):
        if re.search(pattern, n):
            return kind
    return "Other"


# ---------- broker layouts ----------

def detect_broker(words):
    text = text_of(words).lower()
    if re.search(r"sun\s*life", text):
        return "Sun Life"
    if re.search(r"\bssi\b|scotia|scene\+?t?\+", text):
        return "Scotia"
    # Questrade's app never shows its own name, so its labels are used.
    if "questrade" in text or ("last price" in text and "avg" in text) or ("total equity" in text and re.search(r"buying power|market value|open p&l", text)):
        return "Questrade"
    return "Other"


def read_scotia(words, im):
    out = Reading("Scotia")
    lines = group_lines(words)
    start = next((i for i, l in enumerate(lines) if text_of(l).startswith("Investments")), -1)
    expected = None
    if start >= 0:
        m = re.search(r"\((\d+)\)", text_of(lines[start]))
        expected = int(m[1]) if m else None
    current, in_total = None, False
    for line in lines[start + 1:]:
        text = text_of(line)
        head = re.match(r"^(.+?)\s*\((\d{3,5})\)$", text)
        if head and not in_total:
            current = Row(head[1].strip(" -"), head[2], kind=guess_kind(head[1]))
            out.rows.append(current)
            continue
        if text.lower().startswith("total"):
            in_total = True
        value = next((c for c in (cents(w.text) for w in line) if c is not None), None)
        currency = "usd" if "USD" in text else "cad" if "CAD" in text else None
        if value is None or currency is None:
            if in_total and out.total_cad is not None:
                break
            continue
        if in_total:
            setattr(out, "total_" + currency, value)
        elif current:
            setattr(current, currency, value)
    if expected is not None and expected != len(out.rows):
        out.warnings.append(
            f"The screen says {expected} investment accounts, but {len(out.rows)} were read.")
    return out


def _direction(im, w):
    """Up/down from the text colour: OCR cannot read the small arrow."""
    red = green = 0
    box = im.crop((w.left, w.top, w.right, w.top + w.height))
    for r, g, b in box.get_flattened_data():
        if g > r + 30 and g > b + 15:
            green += 1
        elif r > g + 50 and r > b + 30:
            red += 1
    if max(red, green) < 15 or min(red, green) * 3 > max(red, green):
        return ""
    return "+" if green > red else "-"


def read_sun_life(words, im):
    out = Reading("Sun Life")
    width = im.width
    lines = group_lines(words)
    text = "\n".join(text_of(l) for l in lines)
    m = re.search(rf"as of ({MONTHS})[a-z]*\.? (\d{{1,2}}),? (\d{{4}})", text, re.I)
    if m:
        out.screen_date = datetime.strptime(f"{m[1][:3]} {m[2]} {m[3]}", "%b %d %Y").date().isoformat()

    head = next((l for l in lines if re.search(r"(personal|group|workplace) investments", text_of(l), re.I)), None)
    top = head[0].top if head else 0
    above = [c for w in words if w.top < top for c in [cents(w.text)] if c is not None]
    if above:
        out.total_cad = above[-1]

    amounts = sorted((w for w in words if w.top > top and w.left > width * 0.55 and cents(w.text) is not None),
                     key=lambda w: w.top)
    for i, amount in enumerate(amounts):
        upper = amount.top - width * 0.03
        lower = amounts[i + 1].top - width * 0.03 if i + 1 < len(amounts) else amount.top + width * 0.13
        band = [w for w in words if upper <= w.top < lower]
        label = [w for l in group_lines([w for w in band if w.right < amount.left and w.left < width * 0.62])
                 for w in l]
        name = re.sub(r"^[^A-Za-z0-9]+", "", text_of(label)).strip()
        row = Row(name, cad=cents(amount.text), kind=guess_kind(name))
        pct = next((w for w in band if re.match(r"^\d+(\.\d+)?%$", w.text)), None)
        if pct:
            sign = _direction(im, pct)
            tail = text_of([w for w in band if w.left >= pct.right and abs(w.mid - pct.mid) < pct.height])
            tail = re.sub(r"\([l1I]\s*year", "(1 year", tail)
            row.reported = f"{sign}{pct.text} {tail}".strip()
            if not sign:
                out.warnings.append(f"Could not tell if the return for {name or 'a row'} is up or down.")
        out.rows.append(row)
    return out


def read_questrade(words, im):
    """The account home screen: one account, with a summary of its equity below the chart."""
    out = Reading("Questrade")
    lines = group_lines(words)
    texts = [text_of(l) for l in lines]
    first = next((i for i, t in enumerate(texts) if re.match(r"total equity", t, re.I)), None)
    if first is None:
        return out

    # The account picker is the line just above "Total equity".
    above = [w for w in (lines[first - 1] if first else []) if len(w.text) > 1]
    row = Row(re.sub(r"^[^A-Za-z0-9]+|[^A-Za-z0-9)]+$", "", text_of(above)))
    row.kind = guess_kind(row.name)

    def under(label):
        """The amount printed just below a label in the summary."""
        for i in range(len(lines) - 1, first, -1):
            for j, w in enumerate(lines[i]):
                if text_of(lines[i][j:]).lower().startswith(label):
                    for c in words:
                        m = re.match(r"^([+\-−–]?)(\$.+)$", c.text)
                        if m and 0 < c.top - w.top < im.width * 0.09 and abs(c.left - w.left) < im.width * 0.04:
                            value = cents(m[2])
                            if value is not None:
                                return -value if m[1] and m[1] != "+" else value
        return None

    headline = next((c for l in lines[first + 1:first + 4] for w in l for c in [cents(w.text)] if c is not None), None)
    equity, cash, market = under("total equity"), under("cash"), under("market value")
    if "COMBINEDINCAD" in "".join(texts[first:]).replace(" ", "").upper():
        out.market, out.profit = market, under("open p&l")
    value = equity if equity is not None else headline
    if value is None:
        return out
    summary = next((i for i, t in enumerate(texts) if t.lower().startswith("account summary")), first)
    view = "".join(texts[summary:summary + 3]).replace(" ", "").upper()
    currency = "usd" if "INUSD" in view else "cad"
    setattr(row, currency, max(value, 0))
    out.rows.append(row)

    if equity is not None and cash is not None and market is not None:
        setattr(out, "total_" + currency, cash + market)
    elif equity is not None and equity == headline:
        setattr(out, "total_" + currency, headline)
    if value < 0:
        out.warnings.append("This account shows a negative total, which MyFolio can't store.")
    if "COMBINEDINCAD" not in view:
        out.warnings.append("Set the Account summary in Questrade to “Combined in CAD”, or this value may be only part of the account.")
    if re.match(r"all accounts", row.name, re.I):
        out.warnings.append("This screen shows all your Questrade accounts together. Pick one account in Questrade first.")
    change = next((re.match(r"^([+\-−–]?\d+(?:\.\d+)?%) (past [\w ]*?(?:days?|months?|years?)|year to date|all time)?", t, re.I)
                   for t in texts[first + 1:first + 5] if "%" in t), None)
    if change:
        row.reported = change[1] + (f" ({change[2]})" if change[2] else "")
    return out


def decimal(text):
    m = re.search(r"\d[\d,]*(?:\.\d+)?", text or "")
    return Decimal(m[0].replace(",", "")) if m else None


def read_positions(words, im):
    """Questrade's Positions tab. Each stock is a card of five lines:
    symbol and value / Last price / shares @ avg / Open P&L / Today's P&L."""
    out = Reading("Questrade", screen="positions")
    texts = [text_of(l) for l in group_lines(words)]
    tab = next((i for i, t in enumerate(texts) if re.search(r"positions", t, re.I)), None)
    name = re.sub(r"^[^A-Za-z0-9]+|\s+\S$|[^A-Za-z0-9)]+$", "", texts[tab - 1]) if tab else ""
    out.rows.append(Row(name, kind=guess_kind(name)))
    if re.match(r"all accounts", name, re.I):
        out.warnings.append("This screen shows the stocks of all your accounts together. Pick one account in Questrade first.")

    prices = [i for i, t in enumerate(texts) if re.match(r"last price", t, re.I)]
    cut = 0
    for n, i in enumerate(prices):
        end = prices[n + 1] - 1 if n + 1 < len(prices) else len(texts)
        head = re.match(r"^(.+?)\s+([$S]?[\d.,]+)\s*(USD|CAD)\b", texts[i - 1]) if i else None
        shares = next((re.match(r"^([\d.,lI|]+)\s*shares?\b.*?\$\s*([\d.,]+)", t, re.I) for t in texts[i + 1:end]
                       if re.search(r"shares?\b", t, re.I)), None)
        symbol = re.sub(r"[^A-Z0-9.\-]", "", head[1].upper()).strip(".-") if head else ""
        price = decimal(texts[i][10:])
        if not head or not symbol or not shares or price is None:
            cut += 1
            continue
        units, average = decimal(re.sub(r"[lI|]", "1", shares[1])), decimal(shares[2])
        worth = int((units * price * 100).to_integral_value())
        value = cents(head[2].lstrip("S"))
        slack = int(units * Decimal("0.6")) + 2  # the shown price is rounded to the cent
        if value is None or abs(value - worth) > slack:
            # A lost decimal point gives the same digits. Anything else needs a look.
            if value is not None or re.sub(r"\D", "", head[2]) != str(worth):
                out.warnings.append(f"{symbol}: the value on the screen does not match its shares times the last price. Please check it.")
            value = value if value is not None else worth
        gain = next((re.search(r"([+\-−–])\s*\$([\d.,]+)", t) for t in texts[i + 1:end] if re.match(r"open p", t, re.I)), None)
        shown = cents(gain[2]) if gain else None
        if shown is not None:
            shown = shown if gain[1] == "+" else -shown
            if abs(value - int(units * average * 100) - shown) > slack + 3:
                out.warnings.append(f"{symbol}: the average price does not match the profit on the screen. Please check it.")
        out.holdings.append(Holding(symbol, head[3].lower(), value, format(units.normalize(), "f"),
                                    format(price, "f"), format(average, "f")))
    if cut:
        out.warnings.append(f"{cut} stock{'s are' if cut > 1 else ' is'} cut off at the edge. Make sure {'they appear' if cut > 1 else 'it appears'} in full in another screenshot.")
    if not out.holdings:
        out.warnings.append("No stocks were found. Try a clearer screenshot.")
    return out


def read_generic(words, im, broker):
    out = Reading(broker)
    out.warnings.append("This screen layout is not known yet. Check every row, or add rows by hand.")
    previous = ""
    for line in group_lines(words):
        value = next((c for c in (cents(w.text) for w in line) if c is not None), None)
        label = text_of([w for w in line if cents(w.text) is None and w.text not in ("CAD", "USD", "$")])
        if value is None:
            previous = label
            continue
        name = (label if re.search(r"[A-Za-z]{3}", label) else previous)[:80]
        row = Row(name, kind=guess_kind(name))
        setattr(row, "usd" if "USD" in text_of(line) else "cad", value)
        out.rows.append(row)
    return out


def check_total(out):
    if out.screen == "positions":
        return
    for cur in ("cad", "usd"):
        total = getattr(out, "total_" + cur)
        if total is None:
            continue
        added = sum(getattr(r, cur) for r in out.rows)
        if added != total:
            out.warnings.append(
                f"The accounts add up to ${added / 100:,.2f} {cur.upper()}, but the screen "
                f"total is ${total / 100:,.2f}. An amount may be misread or an account cut off.")
    if out.broker in ("Scotia", "Sun Life", "Questrade") and out.total_cad is None and out.total_usd is None:
        out.warnings.append("No total was found on the screen, so the amounts could not be cross-checked.")
    if not out.rows:
        out.warnings.append("No accounts were found. Add them by hand or try a clearer screenshot.")


def read(im):
    """Mode 11 suits text scattered over a screen. If the result has warnings, a
    second mode is tried and the cleaner of the two is kept."""
    best = None
    for mode in (11, 4):
        words = ocr_words(im, mode)
        broker = detect_broker(words)
        if broker == "Scotia":
            out = read_scotia(words, im)
        elif broker == "Sun Life":
            out = read_sun_life(words, im)
        elif broker == "Questrade":
            text = text_of(words).lower()
            out = read_positions(words, im) if "last price" in text and "total equity" not in text else read_questrade(words, im)
        else:
            out = read_generic(words, im, broker)
        check_total(out)
        if best is None or len(out.warnings) < len(best.warnings):
            best = out
        if not best.warnings:
            break
    return best
