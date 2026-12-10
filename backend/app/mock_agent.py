"""Free, offline stand-in for Gemini: a rule-based agent that drives the SAME tools.

It understands simple Hindi/Hinglish/English retailer replies with keyword rules and calls
`CallSession.handle()` exactly as Gemini would, so the whole call flow (identity, recommendations,
ordering, stock limits, clarifications, cross-sell, read-back, confirm, callbacks, escalations,
do-not-call) can be demonstrated and tested with no API key and no cost.

The mock uses Hindi (Hinglish), English and romanized Bengali reply templates.
Other preferred languages use the localized greeting and English follow-up.
"""
from __future__ import annotations

import re

from . import units
from .prompts import opening_line
from .tools import CallSession

# --- keyword rules ---------------------------------------------------------------
_R = lambda p: re.compile(p, re.I)  # noqa: E731
DNC = _R(r"(call mat|phone mat|do not call|don'?t call|dobara (call|phone) mat|never call|mat karna (call|phone))")
HUMAN = _R(r"(manager|sales ?rep|salesman|representative|insaan se|human|kisi (aadmi|insaan)|real person|"
           r"person se baat|speak to (a|someone))")
LEGAL = _R(r"\b(court|legal|police|consumer forum|case kar|lawyer|vakil)\b")
ABUSE = _R(r"\b(bakwas|bewakoof|idiot|stupid|shut up|chup|pagal)\b")
BUSY = _R(r"(busy|baad me|baad mein|later|call back|callback|abhi time nahi|time nahi hai|phir se call|"
          r"phir call|baad mai|(kal|parso|subah|shaam|sham|tomorrow|evening|morning).{0,30}(call|phone)|"
          r"(call|phone) (karna|karo|kar lena|kijiye|kariye))")
COMPETITOR = _R(r"\b(competitor|dabur|bajaj|emami|patanjali|hul|cavinkare|hindustan unilever|dusri company|"
                r"other company)\b")
DISCOUNT = _R(r"(discount|chhoot|chhut|credit|udhaar|udhar|scheme|margin|rate kam|sasta|payment terms|"
              r"extra off|free piece)")
COMPLAINT = _R(r"(complaint|shikayat|galat (maal|quantity|order|aaya)|wrong (quantity|item|product|order)|damage|"
               r"toota|tuta|kam aaya|late aaya|deliver nahi|expired|leak|short aaya)")
STOCKED = _R(r"(stock (hai|full|pada|bhara)|stocked|abhi (sab )?(maal )?hai|maal (hai|pada)|enough stock|"
             r"already have|zarurat nahi|need nahi)")
NOT_INTERESTED = _R(r"(nahi chahiye|not interested|kuch nahi chahiye|no order|order nahi|don'?t need|"
                    r"nothing today|interest nahi|mat bhejo)")
REMOVE = _R(r"\b(hata|hatao|remove|cancel|nikal|mat bhejo|nahi chahiye|drop)\b")
YES = _R(r"\b(haan|haa|ha|han|haanji|yes|yeah|yep|ok|okay|theek|thik|sure|bilkul|confirm|chalega|right|"
         r"correct|sahi|bhej do|kar do|de do|pathiye din|kore din|perfect|done)\b")
NO = _R(r"\b(nahi|nahin|na|no|nope|mat|galat|wrong|not)\b")
ORDER_YES = _R(r"(?:(?:haanji|haan|haa|ha|han|yes|yeah|yep|okay|ok|theek(?: hai)?|thik(?: hai)?|sure|"
               r"bilkul|confirm(?: the order| kar dijiye)?|chalega|right|correct|sahi|bhej do|kar do|"
               r"de do|pathiye din|kore din|done|go ahead|send it)\b[\s,.!]+)*"
               r"(?:ji|please)?[\s,.!]*")
DONE = _R(r"(\bbas\b|that'?s all|itna hi|ho gaya|enough|nothing else|aur kuch nahi|that is all|etukui|ei porjonto|\bfinish)")

_EN = {"i", "the", "is", "yes", "no", "please", "send", "want", "need", "what", "this", "that", "it", "will",
       "can", "you", "me", "my", "for", "of", "to", "pieces", "have", "not", "speaking", "all", "give", "add",
       "make", "we", "our", "shop", "today", "how", "much", "sorry", "thanks", "thank", "would", "like", "okay"}
_HI = {"haan", "nahi", "ji", "hai", "hain", "kar", "bhej", "chahiye", "kitne", "aur", "bas", "mein", "ka", "ki",
       "ke", "theek", "mujhe", "abhi", "se", "hoon", "hu", "dena", "bhejo", "karo", "wala", "wali", "kya"}

T = {
    "Bengali": {
        "who": "Maf korben, eta ki {shop}?",
        "wrong": "Maf korben, bhul nombore phone korechi. Bhalo thakben!",
        "pitch": "Dhonnobad! Apnar niyomito ponnyogulor stock hoyto kome esheche: {items}. Pathiye debo?",
        "pitch_none": "Dhonnobad! Aj ki order korte chan?",
        "added": "Thik ache, {qty} ta {name} order-e jog korechi.",
        "updated": "Thik ache, {name} ekhon {qty} ta.",
        "removed": "{name} order theke bad diyechi.",
        "anything": "Ar kichu lagbe?",
        "ask_qty": "{name} koyta pathabo?",
        "ask_qty_last": "{name} thik koyta pathabo? Goto bar {last} ta niyechilen.",
        "box": "Ekta box-e koyta thake, sei hisab amader kache nei. {name} koyta pathabo?",
        "pack": "{name}-er kon pack-ta chan: {sizes}?",
        "which": "Kon ponnyota chan? {options}",
        "stock_short": "Distributor-er kache {name} ekhon shudhu {available} ta ache. {available} ta pathabo?",
        "oos": "Dukkhoito, distributor-er kache ekhon {name} stock-e nei.",
        "oos_alt": " {alt} ache, eta neben?",
        "moq": "{name} kom pokkhe {moq} ta nite hobe. {moq} ta pathabo?",
        "unclear": "Maf korben, bujhte parini. Ponnyer nam ar koyta lagbe, abar bolben?",
        "offer": "Ekta poramorsho ache. Dekhar jonno {name} {qty} ta pathabo?",
        "offer_no": "Kono oshubidha nei.",
        "readback": "Apnar order: {text} Order-ta pakka korbo?",
        "what_change": "Ki bodlate chan?",
        "what_more": "Bolun, ar ki lagbe?",
        "confirmed": "Apnar order pakka hoyeche. Order nombor {order_id}. Mot {total}. Dhonnobad!",
        "callback": "Thik ache, {when} abar phone korbo. Dhonnobad!",
        "human": "Thik ache, amader sales team apnake phone korbe. Dhonnobad!",
        "discount": "Maf korben, ami chhar ba bakite dewar onumoti dite pari na. Sales manager apnake phone korben.",
        "complaint": "Khub dukkhoito. Apnar obhijog likhe rekhechi. Amader team jogajog korbe. Aj order deben?",
        "dnc": "Birakto korar jonno maf korben. Apnake abar phone kora hobe na. Dhonnobad.",
        "insight": "Janabar jonno dhonnobad. Dorkar hole janaben. Bhalo thakben!",
        "not_interested": "Kono oshubidha nei. Shomoy dewar jonno dhonnobad!",
        "escalate_unclear": "Maf korben, thik bujhte parchi na. Amader sales team apnake abar phone korbe.",
        "legal": "Bujhte perechi. Amader sales manager apnar songe jogajog korben.",
        "silence": "Hello, amar kotha shunte pachchen?",
        "silence_bye": "Mone hochche ekhon kotha bola jachche na. Pore abar phone korbo. Dhonnobad!",
    },
    "Hindi": {
        "who": "Maaf kijiye, kya ye {shop} hai?",
        "wrong": "Maaf kijiye, galat number lag gaya. Aapka din shubh ho!",
        "pitch": "Dhanyavaad ji! Do minute lunga. Aapke regular items khatam hone wale honge: {items}. "
                 "Ye bhej doon?",
        "pitch_none": "Dhanyavaad ji! Aaj kya bhejna hai?",
        "added": "Theek hai, {qty} {name} add kar diya.",
        "updated": "Theek hai, {name} ab {qty} piece.",
        "removed": "{name} hata diya.",
        "anything": "Aur kuch chahiye?",
        "ask_qty": "{name} kitne piece bhejun?",
        "ask_qty_last": "{name} exact kitne piece bhejun? Pichhli baar {last} liye the.",
        "box": "Box ka size hamare paas nahi hai ji. {name} kitne piece bhejun?",
        "pack": "{name} kaunsa pack chahiye: {sizes}?",
        "which": "Kaunsa product ji? {options}",
        "stock_short": "Distributor ke paas abhi sirf {available} piece {name} hain. {available} bhej doon?",
        "oos": "Maaf kijiye, {name} abhi distributor ke paas stock mein nahi hai.",
        "oos_alt": " {alt} available hai, wo chahiye?",
        "moq": "{name} kam se kam {moq} piece mein aata hai. {moq} bhej doon?",
        "unclear": "Maaf kijiye, samajh nahi aaya. Product aur kitne piece, phir se bata denge?",
        "offer": "Ek suggestion: {name}, {why}. Trial ke liye {qty} piece bhej doon?",
        "offer_no": "Koi baat nahi ji.",
        "readback": "Aapka order: {text} Confirm kar doon?",
        "what_change": "Kya badalna hai ji?",
        "what_more": "Bataiye ji, aur kya chahiye?",
        "confirmed": "Order confirm ho gaya, number {order_id}. Total {total}. Distributor jaldi deliver karega. "
                     "Dhanyavaad ji!",
        "callback": "Bilkul ji, main {when} call karungi. Dhanyavaad!",
        "human": "Bilkul ji, hamare sales representative aapko jaldi call karenge. Dhanyavaad!",
        "discount": "Maaf kijiye, discount ya credit main approve nahi kar sakti. Sales manager aapko call karenge. "
                    "Order mein kuch aur?",
        "complaint": "Bahut maafi chahti hoon ji. Maine shikayat darj kar di hai, team aapse sampark karegi. "
                     "Kya aaj ka order bhi lena hai?",
        "dnc": "Maaf kijiye pareshani ke liye. Aapko dobara call nahi aayega. Dhanyavaad.",
        "insight": "Jaankari ke liye dhanyavaad ji. Jab zarurat ho, bata dijiye. Namaste!",
        "not_interested": "Koi baat nahi ji, dhanyavaad. Aapka din shubh ho!",
        "escalate_unclear": "Maaf kijiye, connection theek nahi lag raha. Hamare sales representative aapko call "
                            "karenge. Dhanyavaad!",
        "legal": "Main samajh sakti hoon ji. Hamare sales manager aapse turant sampark karenge. Dhanyavaad.",
        "silence": "Hello ji, kya aap meri awaaz sun pa rahe hain?",
        "silence_bye": "Lagta hai abhi baat nahi ho pa rahi. Main aapko baad mein call karungi. Dhanyavaad!",
    },
    "English": {
        "who": "Sorry, is this {shop}?",
        "wrong": "Sorry for the trouble, wrong number. Have a nice day!",
        "pitch": "Thank you! This will take two minutes. Your regular items should be running low: {items}. "
                 "Shall I send these?",
        "pitch_none": "Thank you! What would you like to order today?",
        "added": "Okay, added {qty} {name}.",
        "updated": "Okay, {name} is now {qty} pieces.",
        "removed": "Removed {name}.",
        "anything": "Anything else?",
        "ask_qty": "How many pieces of {name}?",
        "ask_qty_last": "Exactly how many pieces of {name}? Last time you took {last}.",
        "box": "We don't have a box size for that. How many pieces of {name}?",
        "pack": "Which pack of {name}: {sizes}?",
        "which": "Which product? {options}",
        "stock_short": "The distributor has only {available} pieces of {name} right now. Shall I send {available}?",
        "oos": "Sorry, {name} is out of stock at the distributor right now.",
        "oos_alt": " {alt} is available, would you like that?",
        "moq": "{name} has a minimum of {moq} pieces. Shall I send {moq}?",
        "unclear": "Sorry, I didn't catch that. Could you repeat the product and quantity?",
        "offer": "One suggestion: {name}, {why}. Shall I send {qty} pieces as a trial?",
        "offer_no": "No problem.",
        "readback": "Your order: {text} Shall I confirm?",
        "what_change": "What would you like to change?",
        "what_more": "Sure, what else would you like?",
        "confirmed": "Your order is confirmed, number {order_id}. Total {total}. The distributor will deliver soon. "
                     "Thank you!",
        "callback": "Sure, I'll call you {when}. Thank you!",
        "human": "Sure, our sales representative will call you shortly. Thank you!",
        "discount": "Sorry, I can't approve discounts or credit. Our sales manager will call you. "
                    "Anything else for the order?",
        "complaint": "I'm very sorry about that. I've logged your complaint and the team will contact you. "
                     "Would you still like to place today's order?",
        "dnc": "Sorry for the disturbance. You won't be called again. Thank you.",
        "insight": "Thanks for letting us know. Call us whenever you need stock. Goodbye!",
        "not_interested": "No problem, thank you for your time. Have a nice day!",
        "escalate_unclear": "Sorry, I'm having trouble understanding. Our sales representative will call you back. "
                            "Thank you!",
        "legal": "I understand. Our sales manager will contact you right away. Thank you.",
        "silence": "Hello, can you hear me?",
        "silence_bye": "It seems we can't talk right now. I'll call you back later. Thank you!",
    },
}

_PACK_RE = r"\d+(?:\.\d+)?\s*(?:ml|g|gm|kg|l|ltr|litre|liter|litres)\b"


def _inr(x: float) -> str:
    return f"₹{x:,.0f}"


class MockAgent:
    """Rule-based agent. `start()` returns the opening line; `respond(text)` returns the agent's reply."""

    def __init__(self, call: CallSession):
        self.call = call
        self.lang = call.language if call.language in T else "English"
        self.stage = "IDENTITY"
        self.pitched: list[dict] = []
        self.recs: dict[str, dict] = {}
        self.pending: dict | None = None   # waiting for qty / pack size / stock answer / alternative
        self.offer: dict | None = None
        self.pitch_open = False            # the last question was "shall I send these?"
        self.correcting = False            # the retailer rejected the read-back; re-read after the change

    # --- helpers -----------------------------------------------------------------
    def t(self, key: str, **kw) -> str:
        return T[self.lang][key].format(**kw)

    def tool(self, name: str, **args) -> dict:
        return self.call.handle(name, args)

    def say(self, text: str) -> str:
        self.call.add_transcript("agent", text)
        return text

    def _out(self, text: str) -> str:
        """Say `text` unless the call already ended (end() has said it)."""
        return text if self.stage == "ENDED" else self.say(text)

    def end(self, text: str, outcome: str, summary: str | None = None) -> str:
        self.say(text)
        self.tool("end_call", outcome=outcome, summary=summary or outcome)
        self.stage = "ENDED"
        return text

    def _detect_language(self, text: str) -> None:
        if self.call.language not in ("Hindi", "English"):
            return
        words = set(re.findall(r"[a-z']+", text.lower()))
        en, hi = len(words & _EN), len(words & _HI)
        new = "English" if en >= 2 and hi == 0 else "Hindi" if hi >= 2 and en == 0 else None
        if new and new != self.lang:
            self.lang = new
            self.tool("switch_language", language=new)

    # --- entry points ----------------------------------------------------------------
    def start(self) -> str:
        return self.say(opening_line(self.call.retailer, self.call.language))

    def on_silence(self, count: int) -> str:
        """The retailer said nothing for a while: ask once if they can hear, then book a callback and close."""
        if self.stage == "ENDED":
            return ""
        if count <= 1:
            return self.say(self.t("silence"))
        self.tool("schedule_callback", preferred_time="next calling window", reason="No response on the call")
        return self.end(self.t("silence_bye"), "CALLBACK", "Retailer did not respond; callback booked.")

    def respond(self, text: str) -> str:
        if self.stage == "ENDED":
            return ""
        self.call.add_transcript("retailer", text)
        self._detect_language(text)
        t = text.lower().strip()
        if self.stage == "IDENTITY":
            return self._out(self._identity(t))
        reply = self._global_intents(t)
        if reply is not None:
            return self._out(reply)
        if self.stage == "READ_BACK":
            return self._read_back(t)
        if self.stage == "OFFER":
            return self._offer_answer(t)
        return self._ordering(t)

    # --- stages ----------------------------------------------------------------------
    def _identity(self, t: str) -> str:
        shop_words = {w for w in re.findall(r"[a-z]+", self.call.retailer["retailer_name"].lower()) if len(w) > 3}
        said_shop = bool(shop_words & set(re.findall(r"[a-z]+", t)))
        if NO.search(t) and not YES.search(t) and not said_shop:
            self.tool("confirm_identity", is_correct_retailer=False, speaker="unknown")
            return self.end(self.t("wrong"), "WRONG_PERSON", "Person said this is not the shop.")
        if YES.search(t) or said_shop:
            self.tool("confirm_identity", is_correct_retailer=True, speaker="owner")
            self.stage = "ORDERING"
            reply = self._global_intents(t)      # "haan ji, but busy hoon"
            if reply is not None:
                return reply
            return self._pitch()
        self.tool("note_unclear_input", what="identity")
        return self.t("who", shop=self.call.retailer["retailer_name"])

    def _pitch(self) -> str:
        res = self.tool("get_recommendations")
        self.recs = {r["sku_id"]: r for r in res.get("recommendations", [])}
        self.pitched = list(res.get("recommendations", []))[:3]
        if not self.pitched:
            return self.t("pitch_none")
        unit = "ta" if self.lang == "Bengali" else "piece"
        items = ", ".join(f"{r['display_name']} {r['suggested_qty']} {unit}" for r in self.pitched)
        self.pitch_open = True
        return self.t("pitch", items=items)

    def _global_intents(self, t: str) -> str | None:
        if DNC.search(t):
            self.tool("record_do_not_call", reason="Retailer asked not to be called again")
            return self.end(self.t("dnc"), "DO_NOT_CALL")
        if LEGAL.search(t) or ABUSE.search(t):
            kind = "LEGAL" if LEGAL.search(t) else "ABUSIVE"
            self.tool("escalate_to_human", reason_type=kind, summary=t)
            return self.end(self.t("legal"), "ESCALATED")
        if HUMAN.search(t):
            self.tool("escalate_to_human", reason_type="HUMAN_REQUEST", summary=f"Retailer asked for a person: {t}")
            return self.end(self.t("human"), "ESCALATED")
        if BUSY.search(t) and not self.call.order.lines:
            res = self.tool("schedule_callback", preferred_time=t, reason="Retailer busy")
            return self.end(self.t("callback", when=res["interpreted"]), "CALLBACK")
        if COMPETITOR.search(t):
            self.tool("log_market_insight", insight=t)
            if STOCKED.search(t) or NOT_INTERESTED.search(t) or not self.call.order.lines:
                return self.end(self.t("insight"), "NO_ORDER", "Stocked up; competitor activity noted.")
            return None
        if DISCOUNT.search(t):
            self.tool("escalate_to_human", reason_type="COMMERCIAL_TERMS", summary=f"Discount/credit request: {t}")
            return self.t("discount")
        if COMPLAINT.search(t):
            self.tool("log_complaint", issue=t)
            return self.t("complaint")
        return None

    def _read_back(self, t: str) -> str:
        if self._has_edit(t):
            self.stage = "ORDERING"
            self.correcting = True
            return self.say(self._after_change(" ".join(self._apply_items(t))))
        if YES.search(t) and ORDER_YES.fullmatch(t + " "):
            res = self.tool("confirm_order", retailer_said_yes=True)
            if res["ok"]:
                return self.end(self.t("confirmed", order_id=res["order_id"],
                                       total=_inr(res["order"]["total_value_inr"])), "ORDERED")
            return self.say(res["message"])
        self.stage = "ORDERING"
        self.correcting = True
        return self.say(self.t("what_change"))

    def _offer_answer(self, t: str) -> str:
        offer, self.offer = self.offer, None
        self.stage = "ORDERING"
        q = units.parse_quantity(re.sub(_PACK_RE, " ", t))
        if (YES.search(t) and not NO.search(t)) or q["ok"]:
            qty = q["quantity"] if q["ok"] else offer["suggested_trial_qty"]
            self.tool("record_offer_response", sku_id=offer["sku_id"], accepted=True)
            res = self.tool("add_to_order", sku_id=offer["sku_id"], quantity=str(qty),
                            source=offer["offer_type"])
            prefix = self._result_text(res, offer["display_name"]) + " "
        else:
            self.tool("record_offer_response", sku_id=offer["sku_id"], accepted=False)
            prefix = self.t("offer_no") + " "
        if self.pending:
            self.correcting = True
            return self.say(prefix.strip())
        return self.say(prefix + self._summary_text())

    def _after_change(self, text: str) -> str:
        """What to say after items changed: re-read the order when correcting a read-back (CS17)."""
        self.pitch_open = False
        if self.pending:
            return text
        if self.correcting:
            self.correcting = False
            return text + " " + self._summary_text()
        return text + " " + self.t("anything")

    def _ordering(self, t: str) -> str:
        if self.pending and self.pending["type"] == "qty" and DONE.search(t) and \
                not units.parse_quantity(t)["ok"]:
            self.pending = None                  # "bas" instead of a number: drop the question, wrap up
            return self._out(self._wrap_up())
        if self.pending and self.pending["type"] in ("qty", "alt"):
            other = [r for _, r in self._find_products(re.sub(_PACK_RE, " ", t))
                     if r["matches"][0]["sku_id"] != self.pending.get("sku")]
            if other:
                self.pending = None          # the retailer moved on to another product
        if self.pending:
            reply = self._resolve_pending(t)
            if reply is not None:
                return self._out(reply)
        replies = self._apply_items(t)
        if replies:
            return self.say(self._after_change(" ".join(replies)))
        if self.pitch_open and YES.search(t) and not NO.search(t) and not any(
                r["sku_id"] in self.call.order.lines for r in self.pitched):
            out = []
            for r in self.pitched:
                res = self.tool("add_to_order", sku_id=r["sku_id"], quantity=str(r["suggested_qty"]),
                                source="REPLENISHMENT")
                out.append(self._result_text(res, r["display_name"]))
            self.pitched = []
            return self.say(self._after_change(" ".join(out)))
        if YES.search(t) and not NO.search(t) and self.call.order.lines:
            self.pitch_open = False
            return self.say(self.t("what_more"))
        if DONE.search(t) or (NO.search(t) and self.call.order.lines):
            return self._out(self._wrap_up())
        if NOT_INTERESTED.search(t) or STOCKED.search(t) or (NO.search(t) and not self.call.order.lines):
            return self.end(self.t("not_interested"), "NOT_INTERESTED")
        res = self.tool("note_unclear_input", what=t)
        if res["should_escalate"]:
            self.tool("escalate_to_human", reason_type="UNDERSTANDING_FAILURE",
                      summary="Could not understand the retailer after 3 attempts.")
            return self.end(self.t("escalate_unclear"), "ESCALATED")
        return self.say(self.t("unclear"))

    def _wrap_up(self) -> str:
        if not self.call.order.lines:
            return self.end(self.t("not_interested"), "NOT_INTERESTED")
        res = self.tool("get_cross_sell_offer", retailer_mood=self.call.mood)
        if res.get("allowed"):
            self.offer = res["offer"]
            self.stage = "OFFER"
            why = self.offer["why"].rstrip(".")
            return self.t("offer", name=self.offer["display_name"], why=why, qty=self.offer["suggested_trial_qty"])
        return self._summary_text()

    def _summary_text(self) -> str:
        res = self.tool("get_order_summary")
        if not res["ok"]:
            self.stage = "ORDERING"
            return self.t("anything")
        self.stage = "READ_BACK"
        if self.lang == "Bengali":
            order = self.call.order
            items = ", ".join(
                f"{line.display_name} {line.quantity} ta, protita {_inr(line.unit_price_inr)}, "
                f"ei ponnyer mot {_inr(line.line_value_inr)}"
                for line in order.lines.values()
            )
            return self.t("readback", text=f"{items}. Shob miliye {_inr(order.total_value_inr)}.")
        return self.t("readback", text=res["read_back_text"])

    # --- item parsing ------------------------------------------------------------------
    def _has_edit(self, t: str) -> bool:
        return bool(self._find_products(t))

    def _find_products(self, t: str) -> list[tuple[str, dict]]:
        chunks = [c for c in re.split(r"\s*(?:,|;|\band\b|\baur\b(?!\s*(?:\d+|ek|do|teen)?\s*(?:more|extra)))\s*",
                                      t) if c.strip()]
        found = []
        for chunk in chunks:
            res = self.tool("search_product", query=chunk) if re.search(r"[a-z]{3,}", chunk) else {"matches": []}
            if res.get("matches"):
                found.append((chunk, res))
            elif found and units.parse_quantity(found[-1][0] and re.sub(_PACK_RE, " ", found[-1][0]))["status"] \
                    == units.NO_QUANTITY and units.parse_quantity(chunk)["ok"]:
                found[-1] = (f"{found[-1][0]} {chunk}", found[-1][1])   # "..., 10 bhej do"
        return found

    def _qty_text(self, chunk: str, product: dict | None) -> str:
        if product:
            chunk = re.sub(_PACK_RE, " ", chunk, count=1)
        return chunk

    def _apply_items(self, t: str) -> list[str]:
        replies = []
        for chunk, res in self._find_products(t):
            if res["ambiguous"]:
                without_pack = re.sub(_PACK_RE, " ", chunk)
                q = units.parse_quantity(without_pack)
                query = without_pack if res["needs"] == "pack_size" else chunk
                self.pending = {"type": "sku", "query": query, "qty": chunk if q["ok"] else None}
                m = res["matches"]
                if res["needs"] == "pack_size":
                    line = m[0]["product_name"]
                    sizes = ", ".join(x["pack_size"] for x in m if x["product_name"] == line)
                    replies.append(self.t("pack", name=line, sizes=sizes))
                else:
                    replies.append(self.t("which", options="; ".join(x["display_name"] for x in m[:3])))
                break
            replies.append(self._apply_one(res["matches"][0], chunk))
            if self.pending:
                break
        return replies

    def _apply_one(self, m: dict, chunk: str, qty_text: str | None = None) -> str:
        sku, name = m["sku_id"], m["display_name"]
        lines = self.call.order.lines
        if REMOVE.search(chunk) and sku in lines:
            return self._result_text(self.tool("remove_order_item", sku_id=sku), name)
        qty = qty_text if qty_text is not None else self._qty_text(chunk, m)
        q = units.parse_quantity(qty)
        if q["status"] == units.NO_QUANTITY:
            self.pending = {"type": "qty", "sku": sku, "name": name}
            return self.t("ask_qty", name=name)
        if sku in lines:
            res = self.tool("update_order_item", sku_id=sku, quantity=qty)
        else:
            source = "REPLENISHMENT" if sku in self.recs else "RETAILER_REQUEST"
            res = self.tool("add_to_order", sku_id=sku, quantity=qty, source=source)
        return self._result_text(res, name)

    def _resolve_pending(self, t: str) -> str | None:
        p, self.pending = self.pending, None
        if p["type"] == "qty":
            if YES.search(t) and p.get("suggested") and not units.parse_quantity(t)["ok"]:
                t = str(p["suggested"])
            if NO.search(t) and not units.parse_quantity(t)["ok"]:
                return self.t("anything")
            text = self._apply_one({"sku_id": p["sku"], "display_name": p["name"]}, t, qty_text=t)
            return self._after_change(text)
        if p["type"] == "alt":
            if YES.search(t) and not NO.search(t):
                self.pending = {"type": "qty", "sku": p["sku"], "name": p["name"]}
                return self.t("ask_qty", name=p["name"])
            return self.t("anything")
        if p["type"] == "sku":
            res = self.tool("search_product", query=f"{p['query']} {t}")
            if res.get("matches") and not res["ambiguous"]:
                qty = p["qty"] if p["qty"] else self._qty_text(t, res["matches"][0])
                text = self._apply_one(res["matches"][0], t, qty_text=re.sub(_PACK_RE, " ", qty))
                return self._after_change(text)
            self.pending = p
            res2 = self.tool("note_unclear_input", what="pack size")
            if res2["should_escalate"]:
                self.pending = None
                self.tool("escalate_to_human", reason_type="UNDERSTANDING_FAILURE",
                          summary="Could not resolve the product after 3 attempts.")
                return self.end(self.t("escalate_unclear"), "ESCALATED")
            return self.t("unclear")
        return None

    def _result_text(self, res: dict, name: str) -> str:
        s = res["status"]
        if s == "OK":
            if res.get("removed"):
                return self.t("removed", name=name)
            if res.get("previous_qty") is not None:
                return self.t("updated", name=name, qty=res["quantity"])
            return self.t("added", name=name, qty=res["quantity"])
        sku = res.get("sku_id")
        if s == "EXCEEDS_STOCK":
            self.pending = {"type": "qty", "sku": sku, "name": name, "suggested": res["available"]}
            return self.t("stock_short", name=name, available=res["available"])
        if s == "OUT_OF_STOCK":
            text = self.t("oos", name=name)
            alts = res.get("alternatives") or []
            if alts:
                self.pending = {"type": "alt", "sku": alts[0]["sku_id"], "name": alts[0]["display_name"]}
                text += self.t("oos_alt", alt=alts[0]["display_name"])
            return text
        if s == "BELOW_MOQ":
            self.pending = {"type": "qty", "sku": sku, "name": name, "suggested": res["moq"]}
            return self.t("moq", name=name, moq=res["moq"])
        if s == "NEEDS_CLARIFICATION":
            self.pending = {"type": "qty", "sku": sku, "name": name}
            if res.get("reason") == units.BOX_UNIT:
                return self.t("box", name=name)
            last = self.call.order.last_order_qty(sku)
            return self.t("ask_qty_last", name=name, last=last) if last else self.t("ask_qty", name=name)
        if s == "ALREADY_IN_ORDER":
            return self.t("updated", name=name, qty=res["current_qty"])
        if s == "AMBIGUOUS_SKU":
            return self.t("which", options="; ".join(c["display_name"] for c in res["candidates"][:3]))
        return res.get("message", self.t("unclear"))
