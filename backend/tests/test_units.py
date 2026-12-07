import pytest

from app import units as u

SAFFOLA_GOLD_1L = {"sku_id": "P006", "display_name": "Saffola Gold 1 litre", "pack_size": "1 litre",
                   "pack_size_value": 1000.0, "pack_size_unit": "ml"}
SAFFOLA_GOLD_5L = {**SAFFOLA_GOLD_1L, "sku_id": "P007", "pack_size": "5 litre", "pack_size_value": 5000.0}
OATS_500G = {"sku_id": "P009", "display_name": "Saffola Oats 500 g", "pack_size": "500 g",
             "pack_size_value": 500.0, "pack_size_unit": "g"}


@pytest.mark.parametrize("text,qty", [
    ("10", 10), (12, 12), ("10 pieces", 10), ("das", 10), ("pandrah", 15), ("bees", 20), ("twenty five", 25),
    ("do sau", 200), ("ek sau bees", 120),
    ("ek darjan", 12), ("a dozen", 12), ("aadha darjan", 6), ("half dozen", 6), ("dedh darjan", 18),
    ("do darjan", 24), ("2 dozen", 24),
    ("15 kar do", 15),            # "do" is the verb here, not 2
    ("pandrah bhej do", 15),
])
def test_numbers_and_dozens(text, qty):
    r = u.parse_quantity(text)
    assert r["status"] == u.OK and r["quantity"] == qty


@pytest.mark.parametrize("text,reason", [
    ("2 boxes", u.BOX_UNIT), ("ek peti", u.BOX_UNIT), ("one case", u.BOX_UNIT), ("box", u.BOX_UNIT),
    ("thoda zyada", u.VAGUE), ("a few more than last time", u.VAGUE),     # CS11
    ("pichli baar se thoda zyada", u.VAGUE), ("kuch", u.VAGUE), ("around 10", u.VAGUE),
    ("8-10", u.RANGE), ("10 to 12", u.RANGE), ("das ya barah", u.RANGE),
    ("saade teen", u.FRACTION), ("one and a half", u.FRACTION),
])
def test_never_guess(text, reason):
    r = u.parse_quantity(text)
    assert r["status"] == u.NEEDS_CLARIFICATION and r["reason"] == reason and r["quantity"] is None
    assert r["message"]


@pytest.mark.parametrize("text", ["", None, "bhej do", "haan ji"])
def test_no_quantity(text):
    assert u.parse_quantity(text)["status"] == u.NO_QUANTITY


@pytest.mark.parametrize("text,qty,rel", [("5 more", 5, "+"), ("ek aur", 1, "+"), ("2 kam", 2, "-"),
                                          ("3 less", 3, "-")])
def test_relative_changes(text, qty, rel):
    r = u.parse_quantity(text)
    assert (r["quantity"], r["relative"]) == (qty, rel)


@pytest.mark.parametrize("quantity,unit,product,qty", [
    ("10 litre", None, SAFFOLA_GOLD_1L, 10),
    (10, "litre", SAFFOLA_GOLD_5L, 2),
    ("1 kg", None, OATS_500G, 2),
    ("ek darjan", None, SAFFOLA_GOLD_1L, 12),
])
def test_resolve_with_product(quantity, unit, product, qty):
    r = u.resolve_quantity(quantity, unit, product)
    assert r["ok"] and r["quantity"] == qty


@pytest.mark.parametrize("quantity,product,reason", [
    ("7 litre", SAFFOLA_GOLD_5L, u.PACK_MISMATCH),   # not a whole number of 5 L packs
    ("2 kg", SAFFOLA_GOLD_1L, u.UNIT_MISMATCH),
    ("10 litre", None, u.NEEDS_PRODUCT),
])
def test_resolve_volume_needs_clarification(quantity, product, reason):
    r = u.resolve_quantity(quantity, product=product)
    assert not r["ok"] and r["reason"] == reason


def test_same_as_last_time():
    r = u.resolve_quantity("same as last time", last_order_qty=9)
    assert r["ok"] and r["quantity"] == 9 and r["needs_confirmation"]
    assert u.resolve_quantity("pichli baar jitna")["reason"] == u.NO_LAST_ORDER


def test_vague_mentions_last_order():
    r = u.resolve_quantity("thoda zyada", last_order_qty=9)
    assert not r["ok"] and "9 pieces" in r["message"]
