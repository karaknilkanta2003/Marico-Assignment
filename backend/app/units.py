"""Quantity understanding: spoken quantity -> whole pieces, or a reason to ask.

Gemini understands most speech, but every quantity is checked here before it reaches
the order cart, so the backend never guesses. The rules:

- Numbers in digits, English words or Hindi/Hinglish words ("das", "pandrah", "do sau").
- Dozens: "ek darjan" = 12, "aadha darjan" = 6, "dedh darjan" = 18.
- Litres / kg: converted with the product's pack size (10 litre of Saffola Gold 1 L = 10 pieces).
  A volume that does not divide into whole packs is asked about.
- Box / case / peti / carton: the data has no pieces-per-box figure, so NEEDS_CLARIFICATION
  and the agent asks for pieces.
- Vague amounts ("thoda zyada", "a few more than last time") and ranges ("8-10")
  are never guessed: NEEDS_CLARIFICATION.
- "Same as last time" resolves to the last order quantity, flagged for confirmation.
- "5 more" / "5 aur" / "2 kam" are relative changes (used by update_item).
"""
from __future__ import annotations

import re

# --- result codes -------------------------------------------------------------
OK = "OK"
NEEDS_CLARIFICATION = "NEEDS_CLARIFICATION"
NO_QUANTITY = "NO_QUANTITY"

# reason codes for NEEDS_CLARIFICATION / NO_QUANTITY
BOX_UNIT = "BOX_UNIT"
VAGUE = "VAGUE"
RANGE = "RANGE"
FRACTION = "FRACTION"
MULTIPLE_NUMBERS = "MULTIPLE_NUMBERS"
NEEDS_PRODUCT = "NEEDS_PRODUCT"
PACK_MISMATCH = "PACK_MISMATCH"
UNIT_MISMATCH = "UNIT_MISMATCH"
NO_LAST_ORDER = "NO_LAST_ORDER"
NOT_A_NUMBER = "NOT_A_NUMBER"

# --- vocabulary ----------------------------------------------------------------
_EN_NUMBERS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30,
    "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_HI_NUMBERS = {
    "ek": 1, "do": 2, "teen": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5, "chhe": 6,
    "chhah": 6, "saat": 7, "aath": 8, "nau": 9, "das": 10,
    "dus": 10, "gyarah": 11, "gyara": 11, "barah": 12, "baarah": 12, "terah": 13,
    "chaudah": 14, "chauda": 14, "pandrah": 15, "pandra": 15, "solah": 16, "satrah": 17,
    "satra": 17, "atharah": 18, "athara": 18, "unnis": 19, "unees": 19, "bees": 20,
    "ikkis": 21, "bais": 22, "baees": 22, "teis": 23, "tees": 30, "chaubis": 24, "pachis": 25,
    "pachees": 25, "chhabbis": 26, "sattais": 27, "athais": 28, "atthais": 28, "untees": 29,
    "paintees": 35, "chalis": 40, "chaalis": 40, "paintalis": 45, "pachas": 50, "pachaas": 50,
    "sattar": 70, "assi": 80, "nabbe": 90,
}
_WORD_NUMBERS = {**_EN_NUMBERS, **_HI_NUMBERS}
_FRACTIONS = {"half": 0.5, "aadha": 0.5, "adha": 0.5, "aadhi": 0.5, "adhi": 0.5,
              "dedh": 1.5, "derh": 1.5, "dhai": 2.5, "dhaai": 2.5, "dhaii": 2.5}
_SAADE = {"saade", "sade", "saadhe", "sadhe"}           # "saade teen" = 3.5
_HUNDRED = {"hundred", "sau", "so"}
_THOUSAND = {"thousand", "hazaar", "hazar", "hajar"}

_PIECE_WORDS = {"piece", "pieces", "pcs", "pc", "nos", "unit", "units", "bottle", "bottles",
                "packet", "packets", "pack", "packs", "pouch", "pouches", "jar", "jars", "tube", "tubes",
                "can", "cans", "peace", "pis", "pees"}
_DOZEN_WORDS = {"dozen", "dozens", "darjan", "darjen", "darzan", "dozan", "dazan", "doz", "dz"}
_BOX_WORDS = {"box", "boxes", "case", "cases", "carton", "cartons", "peti", "petti", "petiyan", "crate",
              "crates", "strip", "strips", "bundle", "bundles", "outer", "outers", "dabba", "dabbe", "packing"}
_MEASURE_WORDS = {"litre": ("ml", 1000), "liter": ("ml", 1000), "ltr": ("ml", 1000), "l": ("ml", 1000),
                  "litres": ("ml", 1000), "liters": ("ml", 1000), "ml": ("ml", 1),
                  "kg": ("g", 1000), "kilo": ("g", 1000), "kgs": ("g", 1000), "g": ("g", 1),
                  "gm": ("g", 1), "gram": ("g", 1), "grams": ("g", 1)}
_VERBS_BEFORE_DO = {"kar", "karo", "de", "bhej", "rakh", "likh", "daal", "dal", "bana", "chala", "le",
                    "bata", "batado", "bol", "dikha", "laga", "badha", "ghata", "hata", "nikal"}

_VAGUE = re.compile(
    r"\b(thoda|thodi|thode|kuch|few|some|several|zyada|jyada|jada|bahut|lots?|enough|"
    r"a\s+bit|a\s+little|more\s+than|less\s+than|kam\s+se\s+kam|around|about|approx\w*|lagbhag|"
    r"jitna\s+chahiye|whatever|jo\s+bhi)\b", re.I)
_SAME_AS_LAST = re.compile(
    r"\b(same\s+as\s+(last|before|previous)|last\s+time\s+(jitna|wala|jaisa)|pichhli\s+baar|pichli\s+baar|"
    r"utna\s+hi|wahi|usual|as\s+usual|hamesha\s+(jitna|wala)|same\s+quantity|same\s+qty|same)\b", re.I)
_RANGE = re.compile(r"(\d+)\s*(?:-|–|to|se|ya|or)\s*(\d+)", re.I)
_PLUS = re.compile(r"\b(more|extra|aur|add|additional|zyada\s+kar)\b", re.I)
_MINUS = re.compile(r"\b(less|kam|minus|ghata|reduce|fewer)\b", re.I)


def _result(status: str, *, quantity: int | None = None, reason: str | None = None, message: str | None = None,
            amount: float | None = None, unit: str | None = None, relative: str | None = None,
            needs_confirmation: bool = False) -> dict:
    return {"status": status, "ok": status == OK, "quantity": quantity, "reason": reason, "message": message,
            "amount": amount, "unit": unit, "relative": relative, "needs_confirmation": needs_confirmation}


def _segments(text: str) -> list[dict]:
    """Split text into number segments: [{'value': float, 'unit': 'piece'|'dozen'|'box'|'ml'|'g'|None}]."""
    tokens = re.findall(r"\d+(?:\.\d+)?|[a-z]+", text.lower())
    has_other_number = any(t[0].isdigit() or (t in _WORD_NUMBERS and t != "do") or t in _FRACTIONS
                           for t in tokens)
    segs: list[dict] = []
    cur: float | None = None
    saade = False
    prev = None

    def flush(unit=None):
        nonlocal cur
        if cur is not None:
            segs.append({"value": cur, "unit": unit})
            cur = None

    for i, t in enumerate(tokens):
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        if t[0].isdigit():
            if cur is not None and prev is not None and prev[0].isdigit():
                flush()
            cur = (cur or 0) + float(t) + (0.5 if saade else 0)
            saade = False
        elif t == "do" and (has_other_number or prev in _VERBS_BEFORE_DO) and nxt not in _DOZEN_WORDS | _HUNDRED:
            flush()                                           # "15 kar do" / "bhej do": verb, not 2
        elif t in _WORD_NUMBERS:
            n = _WORD_NUMBERS[t]
            if cur is not None and not (cur >= 20 and n < 10 and cur % 10 == 0) and prev not in _HUNDRED:
                flush()
            cur = (cur or 0) + n + (0.5 if saade else 0)
            saade = False
        elif t in _SAADE:
            saade = True
        elif t in _FRACTIONS:
            cur = (cur or 0) + _FRACTIONS[t]
        elif t == "and" and cur is not None and nxt in {"a", "half"}:
            pass                                              # "one and a half"
        elif t == "a" and nxt == "half" and cur is not None:
            pass
        elif t == "a" and nxt in _DOZEN_WORDS | _HUNDRED:
            cur = 1
        elif t in _HUNDRED and (cur is not None or t != "so"):
            cur = (cur or 1) * 100
        elif t in _THOUSAND:
            cur = (cur or 1) * 1000
        elif t in _DOZEN_WORDS:
            if cur is None:
                cur = 1                                       # "darjan" alone = 1 dozen
            flush("dozen")
        elif t in _BOX_WORDS:
            flush("box") if cur is not None else segs.append({"value": None, "unit": "box"})
        elif t in _PIECE_WORDS:
            flush("piece")
        elif t in _MEASURE_WORDS:
            flush(t)
        else:
            flush()
        prev = t
    flush()
    return segs


def parse_quantity(text: str | int | float | None) -> dict:
    """Parse a spoken quantity phrase. Pieces are returned when they are known without the product;
    litre/kg amounts come back with `unit` set and status NEEDS_CLARIFICATION / NEEDS_PRODUCT
    (use `to_units` or `resolve_quantity` with the product to convert)."""
    if text is None or (isinstance(text, str) and not text.strip()):
        return _result(NO_QUANTITY, reason=NOT_A_NUMBER, message="No quantity given. Ask how many pieces.")
    if isinstance(text, (int, float)):
        return _pieces(float(text), "piece")
    s = text.strip().lower()

    if _RANGE.search(s) or re.search(r"\b(\w+)\s+(ya|or)\s+(\w+)\b", s) and \
            sum(1 for t in re.findall(r"[a-z]+", s) if t in _WORD_NUMBERS and t != "do") >= 2:
        return _result(NEEDS_CLARIFICATION, reason=RANGE,
                       message="The retailer gave a range. Ask for one exact number of pieces.")

    relative = "+" if _PLUS.search(s) else "-" if _MINUS.search(s) else None
    segs = _segments(s)
    numbered = [g for g in segs if g["value"] is not None]

    if not numbered:
        if any(g["unit"] == "box" for g in segs):
            return _result(NEEDS_CLARIFICATION, reason=BOX_UNIT, unit="box",
                           message="Box/case sizes are not in the catalogue. Ask how many pieces.")
        if _VAGUE.search(s) or relative:   # checked first: "pichli baar se thoda zyada" is vague
            return _result(NEEDS_CLARIFICATION, reason=VAGUE,
                           message="The quantity is vague. Ask for an exact number of pieces; do not guess.")
        if _SAME_AS_LAST.search(s):
            return _result(NEEDS_CLARIFICATION, reason="SAME_AS_LAST", unit="piece",
                           message="Retailer wants the same quantity as last time.")
        return _result(NO_QUANTITY, reason=NOT_A_NUMBER, message="No quantity found. Ask how many pieces.")

    if _VAGUE.search(s) and not relative:
        return _result(NEEDS_CLARIFICATION, reason=VAGUE,
                       message="The quantity is approximate. Ask for an exact number of pieces; do not guess.")

    counts = [g for g in numbered if g["unit"] not in _MEASURE_WORDS]
    measures = [g for g in numbered if g["unit"] in _MEASURE_WORDS]
    if len({(g["value"], g["unit"]) for g in counts}) > 1:
        return _result(NEEDS_CLARIFICATION, reason=MULTIPLE_NUMBERS,
                       message="More than one quantity was heard. Ask which number of pieces is right.")
    if counts:
        g = counts[0]
        res = _pieces(g["value"], g["unit"] or "piece")
    elif len(measures) == 1:
        family, factor = _MEASURE_WORDS[measures[0]["unit"]]
        res = _result(NEEDS_CLARIFICATION, reason=NEEDS_PRODUCT, amount=measures[0]["value"] * factor,
                      unit=family, message="Quantity given as volume/weight; convert with the product's pack size.")
    else:
        return _result(NEEDS_CLARIFICATION, reason=MULTIPLE_NUMBERS,
                       message="More than one quantity was heard. Ask which number of pieces is right.")
    res["relative"] = relative
    return res


def _pieces(value: float, unit: str) -> dict:
    if unit == "box":
        return _result(NEEDS_CLARIFICATION, reason=BOX_UNIT, amount=value, unit="box",
                       message=f"{value:g} box(es): the catalogue has no pieces-per-box figure. "
                               "Ask how many pieces that is.")
    pieces = value * 12 if unit == "dozen" else value
    if abs(pieces - round(pieces)) > 1e-9:
        return _result(NEEDS_CLARIFICATION, reason=FRACTION, amount=value, unit=unit,
                       message="Only whole pieces can be ordered. Ask for a whole number of pieces.")
    return _result(OK, quantity=int(round(pieces)), amount=value, unit=unit)


def to_units(amount: float, unit: str, product: dict | None) -> dict:
    """Convert a volume/weight (in ml or g) to whole packs of `product`."""
    if product is None:
        return _result(NEEDS_CLARIFICATION, reason=NEEDS_PRODUCT, amount=amount, unit=unit,
                       message="Which product? The volume can only be converted for a specific pack size.")
    pack, pack_unit = product.get("pack_size_value"), product.get("pack_size_unit")
    if not pack or pack_unit != unit:
        return _result(NEEDS_CLARIFICATION, reason=UNIT_MISMATCH, amount=amount, unit=unit,
                       message=f"{product.get('display_name', 'This product')} is sold as {product.get('pack_size')} "
                               "packs. Ask how many pieces.")
    packs = amount / pack
    if abs(packs - round(packs)) > 1e-9 or round(packs) == 0:
        return _result(NEEDS_CLARIFICATION, reason=PACK_MISMATCH, amount=amount, unit=unit,
                       message=f"{amount:g} {unit} is not a whole number of {product.get('pack_size')} packs. "
                               "Ask how many pieces.")
    return _result(OK, quantity=int(round(packs)), amount=amount, unit=unit)


def resolve_quantity(quantity: str | int | float | None, unit: str | None = None, product: dict | None = None,
                     last_order_qty: int | None = None) -> dict:
    """Turn what the agent heard (number and/or words, optional unit) into whole pieces of `product`."""
    if isinstance(quantity, (int, float)) and not isinstance(quantity, bool) and quantity <= 0:
        return _pieces(float(quantity), "piece")             # keep the sign: the cart rejects it
    if isinstance(quantity, (int, float)) and not isinstance(quantity, bool):
        text = f"{quantity:g} {unit or ''}".strip()
    else:
        text = " ".join(str(x) for x in (quantity, unit) if x not in (None, "")).strip()
    res = parse_quantity(text)
    if res["reason"] == NEEDS_PRODUCT:
        conv = to_units(res["amount"], res["unit"], product)
        conv["relative"] = res["relative"]
        return conv
    if res["reason"] == "SAME_AS_LAST":
        if last_order_qty:
            return _result(OK, quantity=int(last_order_qty), amount=last_order_qty, unit="piece",
                           needs_confirmation=True,
                           message=f"Same as last time = {int(last_order_qty)} pieces. Confirm the number aloud.")
        return _result(NEEDS_CLARIFICATION, reason=NO_LAST_ORDER,
                       message="No previous order for this product. Ask how many pieces.")
    if res["reason"] == VAGUE and last_order_qty:
        res["message"] += f" (Last order was {int(last_order_qty)} pieces; you may mention it.)"
    return res
