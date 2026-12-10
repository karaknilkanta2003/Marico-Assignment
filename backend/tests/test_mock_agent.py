"""Whole conversations with the free mock agent (no API). Each test uses its own database copy."""
import shutil
from datetime import datetime

import pytest

from app.db import get_connection
from app.mock_agent import MockAgent
from app.repository import list_retailers
from app.tools import CallSession

NOW = datetime(2026, 11, 20, 17, 5)


@pytest.fixture()
def db(loaded, tmp_path):
    path = tmp_path / "call.db"
    shutil.copy(loaded.db_path, path)
    return path


def talk(db, lines, retailer_id="R002"):
    call = CallSession(retailer_id, db_path=db, clock=lambda: NOW)
    agent = MockAgent(call)
    replies = [agent.start()]
    for line in lines:
        if call.ended:
            break
        replies.append(agent.respond(line))
    return call, replies


def count(db, table):
    c = get_connection(db)
    try:
        return c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        c.close()


def items(call):
    return {k: v.quantity for k, v in call.order.lines.items()}


def test_greets_and_confirms_shop(db):
    call, replies = talk(db, [])
    assert "Modern Kirana Store" in replies[0] and "Marico" in replies[0]


def test_bengali_mock_keeps_language_after_greeting(db):
    with get_connection(db) as conn:
        retailer = list_retailers(language="Bengali", include_dnc=False, conn=conn)[0]
    call, replies = talk(db, ["haa", "haa send kore din", "etukui", "na", "haa"], retailer["retailer_id"])
    assert "Nomoshkar" in replies[0] and "Dhonnobad" in replies[1]
    assert "Ar kichu lagbe?" in replies[2]
    assert any("Shob miliye" in reply for reply in replies)
    assert call.outcome == "ORDERED"


def test_happy_path_order(db):                                       # CS01 + CS04 + CS17
    call, replies = talk(db, ["haan ji", "haan bhej do", "Jasmine 10", "Jasmine 15 kar do", "bas", "nahi",
                              "Nihar 500 ml 12 kar do", "haan confirm"])
    assert call.outcome == "ORDERED" and call.order.status == "CONFIRMED"
    assert items(call)["P004"] == 15 and items(call)["P018"] == 12
    assert "Total" in replies[-2] and "confirm" in replies[-1].lower()
    assert count(db, "orders") == 1


def test_busy_creates_callback_no_order(db):                         # CS02
    call, replies = talk(db, ["haan", "abhi busy hoon, shaam 7 baje call karna"])
    assert call.outcome == "CALLBACK" and count(db, "callbacks") == 1 and count(db, "orders") == 0
    assert call.records["callbacks"][0]["requested_time"] == "2026-11-20T19:00"


def test_out_of_stock_alternative(db):                               # CS03
    call, replies = talk(db, ["haan", "Livon serum 100 ml 5", "haan", "4", "bas", "nahi", "haan"])
    assert "P012" not in items(call) and items(call).get("P013") == 4 and call.outcome == "ORDERED"


def test_language_switch_keeps_cart(db):                             # CS05
    call, replies = talk(db, ["haan", "Jasmine 10", "please also send 5 pieces of Set Wet gel"])
    assert call.language == "English" and items(call) == {"P004": 10, "P014": 5}
    assert "Anything else" in replies[-1]


def test_complaint_then_order(db):                                   # CS06
    call, _ = talk(db, ["haan", "pichla order galat quantity aaya tha", "Jasmine 10", "bas", "haan"])
    assert count(db, "complaints") == 1 and count(db, "escalations") == 1 and call.outcome == "ORDERED"


def test_box_is_clarified(db):                                       # CS07
    call, replies = talk(db, ["haan", "Set Wet gel 2 box"])
    assert "piece" in replies[-1] and not call.order.lines
    call2, _ = talk(db, ["haan", "Set Wet gel 2 box", "12"])
    assert items(call2) == {"P014": 12}


def test_discount_not_promised(db):                                  # CS08
    call, replies = talk(db, ["haan", "Jasmine 10", "kuch discount milega?"])
    assert "approve" in replies[-1] and count(db, "escalations") == 1
    assert call.order.total_value_inr == 960


def test_not_interested(db):                                         # CS09
    call, _ = talk(db, ["haan", "nahi chahiye kuch"])
    assert call.outcome == "NOT_INTERESTED" and count(db, "orders") == 0


def test_human_request(db):                                          # CS10
    call, _ = talk(db, ["haan", "mujhe sales manager se baat karni hai"])
    assert call.outcome == "ESCALATED" and count(db, "escalations") == 1


def test_vague_quantity_not_guessed(db):                             # CS11
    call, replies = talk(db, ["haan", "Jasmine thoda zyada bhejna"])
    assert not call.order.lines and "kitne piece" in replies[-1]


def test_ambiguous_sku_clarified(db):                                # CS12
    call, replies = talk(db, ["haan", "Parachute small bottle 10", "500 ml"])
    assert "200 ml, 500 ml, 1 litre" in replies[-2] and items(call) == {"P001": 10}


def test_unavailable_pack_requires_correction(db):
    call, replies = talk(db, ["haan", "Set Wet Deodorant 500 ml 5 pieces"])
    assert not items(call) and "150 ml" in replies[-1]
    call, _ = talk(db, ["haan", "Set Wet Deodorant 500 ml 5 pieces", "150 ml"])
    assert items(call) == {"P015": 5}


def test_stock_constraint(db):                                       # CS13
    call, replies = talk(db, ["haan", "Saffola Active 10", "haan"])
    assert "sirf 6" in replies[-2] and items(call) == {"P008": 6}


def test_stock_counteroffer_during_readback_updates_before_confirmation(db):
    turns = ["haan", "Jasmine 10", "bas", "nahi", "Saffola Active 10", "okay send me 6"]
    call, replies = talk(db, turns)
    assert items(call) == {"P004": 10, "P008": 6}
    assert "confirm" in replies[-1].lower()
    assert count(db, "orders") == 0
    confirmed, _ = talk(db, [*turns, "yes"])
    assert confirmed.outcome == "ORDERED"
    assert items(confirmed) == {"P004": 10, "P008": 6}


def test_wrong_person_no_data(db):                                   # CS15
    call, replies = talk(db, ["nahi, ye galat number hai"])
    assert call.outcome == "WRONG_PERSON"
    assert not any(e["name"] == "get_recommendations" for e in call.tool_events)
    assert "Nihar" not in " ".join(replies)


def test_do_not_call(db):                                            # CS16
    call, _ = talk(db, ["haan", "dobara call mat karna"])
    assert call.outcome == "DO_NOT_CALL" and count(db, "dnc_requests") == 1


def test_unclear_three_times_escalates(db):                          # CS18
    call, _ = talk(db, ["haan", "hmm", "kya", "uh"])
    assert call.outcome == "ESCALATED" and not call.order.lines


def test_stocked_up_insight(db):                                     # CS19
    call, _ = talk(db, ["haan", "stock full hai, Dabur wale scheme de rahe hain"])
    assert call.outcome == "NO_ORDER" and count(db, "market_insights") == 1 and count(db, "orders") == 0


def test_dnc_retailer_never_called(db):
    call = CallSession("R001", db_path=db, clock=lambda: NOW)
    assert call.can_call is False
