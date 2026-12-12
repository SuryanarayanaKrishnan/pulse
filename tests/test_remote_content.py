from datetime import date

from app.services import remote_content as rc
from app.services.card_intel import load_intel
from app.services.packs import PACK_DIR, all_packs, load_packs, manifest

TODAY = date(2026, 12, 12)


def _intel(*items):
    return {"as_of": "2026-12-10", "items": list(items)}


def _item(id_, kind="offer_change", tier="free", status="active", **kw):
    return {
        "id": id_,
        "kind": kind,
        "title": f"Title {id_}",
        "body": "Body. " * 10,
        "card_ids": ["a"],
        "severity": "info",
        "confidence": "reported",
        "status": status,
        "tier": tier,
        "valid_from": "2026-11-01",
        "valid_until": None,
        "last_confirmed": "2026-12-01",
        "sources": [{"kind": "reddit", "url": "https://www.reddit.com/r/x/1"}],
        **kw,
    }


def _catalog(*offers):
    cards = []
    for i, (until, src) in enumerate(offers):
        w = {"text": f"Bonus {i}", "valid_until": until}
        if src:
            w["source_url"] = src
            w["verified_on"] = "2026-12-01"
        cards.append({"id": f"c{i}", "issuer": "Bank", "name": f"Card {i}", "welcome_offer": w})
    cards.append({"id": "none", "issuer": "Bank", "name": "Plain", "welcome_offer": {"text": "x"}})
    return {"cards": cards}


def test_news_lists_ending_offers_then_reviewed_free_changes():
    intel = _intel(
        _item("free-change"),
        _item("plus-change", tier="plus"),
        _item("watching", status="watching"),
        _item("combo", kind="combo"),
        _item("expired", valid_until="2026-12-01"),
        _item("newer-bonus", kind="bonus", last_confirmed="2026-12-09"),
    )
    catalog = _catalog(
        ("2026-12-20", "https://bank.ae/offer"),
        ("2026-12-13", None),
        ("2026-12-11", None),  # ended yesterday
        ("2027-03-01", None),  # too far out
        ("not a date", None),
    )
    news = rc.card_news_pack(intel, catalog, TODAY)
    assert news["version"] == 20261212
    ids = [i["id"] for i in news["items"]]
    assert ids == ["offer-ending-c1-2026-12-13", "offer-ending-c0-2026-12-20", "newer-bonus", "free-change"]
    ending = news["items"][1]
    assert ending["url"] == "https://bank.ae/offer" and ending["confidence"] == "verified"
    assert ending["title"] == "Bank Card 0: welcome offer ends 20 Dec"
    assert news["items"][0]["url"] is None and news["items"][0]["confidence"] == "reported"


def test_news_never_passes_on_a_non_https_link():
    intel = _intel(_item("x", sources=[{"kind": "reddit", "url": "http://evil.example"}]))
    assert rc.card_news_pack(intel, {"cards": []}, TODAY)["items"][0]["url"] is None


def test_tips_put_a_few_free_items_first_and_keep_the_hand_tips():
    hand = {"version": 3, "items": [{"id": "welcome-tip", "title": "t", "body": "b", "audience": "all"}]}
    intel = _intel(_item("free-a"), _item("plus-b", tier="plus"), _item("free-c", kind="caveat"))
    tips = rc.tips_pack(hand, intel, _catalog(("2026-12-15", None)), TODAY)
    assert tips["version"] == 2026121203
    ids = [t["id"] for t in tips["items"]]
    assert ids[0] == "derived-offer-ending-c0-2026-12-15"
    assert "derived-plus-b" not in ids and ids[-1] == "welcome-tip"
    derived = [t for t in tips["items"] if t.get("derived")]
    assert len(derived) == 3 and all(t["audience"] == "all" for t in derived)
    assert all(len(t["body"]) <= rc.TIP_BODY_MAX + 1 for t in derived)
    assert derived[1]["url"].startswith("https://")


def test_tips_hand_version_must_fit_two_digits():
    import pytest

    with pytest.raises(ValueError):
        rc.tips_pack({"version": 100, "items": []}, _intel(), {"cards": []}, TODAY)


def test_shipped_data_builds_valid_packs():
    packs = all_packs(TODAY)
    assert {"card_combos", "card_news", "tips", "parser_rules"} <= packs.keys()
    for name in ("card_combos", "card_news"):
        assert isinstance(packs[name]["version"], int) and isinstance(packs[name]["items"], list)
    combos = packs["card_combos"]["items"]
    assert combos and all({"id", "kind", "title", "tier"} <= c.keys() for c in combos)
    watching = {i["id"] for i in load_intel()["items"] if i.get("status") == "watching"}
    assert not watching & {c["id"] for c in combos}
    # Builds already installed only accept tips with an id, title and body.
    assert all(t["id"] and t["title"] and t["body"] for t in packs["tips"]["items"])
    assert packs["tips"]["version"] > load_packs(PACK_DIR)["tips"]["version"]


def test_versions_move_forward_each_day():
    a, b = all_packs(date(2026, 12, 12)), all_packs(date(2026, 12, 13))
    for name in ("card_combos", "card_news", "tips"):
        assert b[name]["version"] > a[name]["version"]
    assert manifest(b)["packs"]["card_news"]["version"] == 20261213


def test_short_cuts_on_a_sentence():
    assert rc._short("Alpha beta. Gamma delta. " + "x" * 300, 30) == "Alpha beta. Gamma delta."
    assert rc._short("word " * 100, 22).endswith("…")


async def test_derived_packs_are_served_and_signed(make_client):
    c = make_client()
    m = (await c.get("/v1/packs")).json()["payload"]["packs"]
    assert {"card_combos", "card_news"} <= m.keys()
    for name in ("card_combos", "card_news"):
        r = await c.get(f"/v1/packs/{name}")
        assert r.status_code == 200
        assert r.json()["payload"]["version"] == m[name]["version"]
