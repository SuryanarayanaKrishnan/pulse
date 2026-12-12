"""Card content the app downloads as packs instead of shipping in a build.

Built every day from the reviewed data in ``data/cards`` so the routines that refresh that data (the daily
offer watch, the weekly Reddit intel review) reach phones on the next deploy, with no app release:

- ``card_combos``: the default combos, tips and caveats (mostly from r/UAECreditCards, reviewed by a human).
  Same item shape as ``GET /v1/cards/combos`` and the app's bundled ``assets/catalog/combos.json``.
- ``card_news``: what changed for cards: welcome offers about to end (from the catalog) and reviewed offer
  changes and bonuses (from intel). Raw page diffs from the offer watch are left out on purpose: they are
  unreviewed scraped text and go to a human first.
- ``tips``: the hand-written tips pack plus a few of the items above, marked ``derived``. Builds already
  installed show the ``tips`` pack, so this is how they get card news without an update. Newer builds skip
  derived tips because they show the same items in their own sections.

Versions are the Dubai date as an integer (20261212), so a phone takes each day's copy once. The hand-written
tips pack keeps its own version in the last two digits. Only free-tier intel goes into news and tips; plus
items stay in ``card_combos``, where the app shows them locked. Nothing here is about users.
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from app.services import card_intel

ROOT = Path(__file__).resolve().parents[2]
CATALOG_PATH = ROOT / "data" / "cards" / "catalog.json"

DERIVED_PACKS = ("card_combos", "card_news")
NEWS_ENDING_WITHIN_DAYS = 30
NEWS_MAX_ITEMS = 30
TIPS_ENDING_WITHIN_DAYS = 14
TIPS_MAX_DERIVED = 4
TIP_BODY_MAX = 220
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def day_version(today: date) -> int:
    return int(today.strftime("%Y%m%d"))


def _https(url: Any) -> str | None:
    return url if isinstance(url, str) and url.startswith("https://") else None


def _short(text: str, limit: int = TIP_BODY_MAX) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("; "))
    return cut[: end + 1] if end > limit // 2 else cut.rsplit(" ", 1)[0] + "…"


def _day(d: date) -> str:
    return f"{d.day} {_MONTHS[d.month - 1]}"


def card_combos_pack(intel: dict[str, Any], today: date) -> dict[str, Any]:
    # 'watching' items are unproven; they never ship to the app's default list (as in the bundled copy).
    items = [r.out() for r in card_intel.starter_items(intel, today) if r.item.get("status") != "watching"]
    return {"version": day_version(today), "as_of": intel["as_of"], "items": items}


def _ending_offers(catalog: dict[str, Any], today: date, within_days: int) -> list[dict[str, Any]]:
    out = []
    for c in catalog.get("cards", []):
        w = c.get("welcome_offer") or {}
        try:
            until = date.fromisoformat(w["valid_until"])
        except (KeyError, TypeError, ValueError):
            continue
        if not today <= until <= today + timedelta(days=within_days) or not w.get("text"):
            continue
        out.append(
            {
                "id": f"offer-ending-{c['id']}-{until.isoformat()}",
                "kind": "offer_ending",
                "title": f"{c['issuer']} {c['name']}: welcome offer ends {_day(until)}",
                "body": w["text"],
                "card_ids": [c["id"]],
                "date": until.isoformat(),
                "valid_until": until.isoformat(),
                "url": _https(w.get("source_url")),
                "checked_on": w.get("verified_on"),
                "confidence": "verified" if w.get("verified_on") else "reported",
            }
        )
    return out


def _intel_news(intel: dict[str, Any], today: date) -> list[dict[str, Any]]:
    out = []
    for it in intel.get("items", []):
        if it.get("kind") not in {"offer_change", "bonus"} or it.get("status") != "active":
            continue
        if it.get("tier", card_intel.DEFAULT_TIER) != "free" or not card_intel.is_active(it, today):
            continue
        urls = [u for u in (_https(s.get("url")) for s in it.get("sources", [])) if u]
        out.append(
            {
                "id": it["id"],
                "kind": it["kind"],
                "title": it["title"],
                "body": it["body"],
                "card_ids": it["card_ids"],
                "date": it.get("last_confirmed") or it.get("first_seen") or intel["as_of"],
                "valid_until": it.get("valid_until"),
                "url": urls[0] if urls else None,
                "confidence": it["confidence"],
            }
        )
    return out


def card_news_pack(intel: dict[str, Any], catalog: dict[str, Any], today: date) -> dict[str, Any]:
    ending = sorted(
        _ending_offers(catalog, today, NEWS_ENDING_WITHIN_DAYS), key=lambda i: (i["date"], i["id"])
    )
    reviewed = sorted(_intel_news(intel, today), key=lambda i: (i["date"], i["id"]), reverse=True)
    return {
        "version": day_version(today),
        "as_of": today.isoformat(),
        "items": (ending + reviewed)[:NEWS_MAX_ITEMS],
    }


def tips_pack(
    hand: dict[str, Any], intel: dict[str, Any], catalog: dict[str, Any], today: date
) -> dict[str, Any]:
    hand_version = hand["version"]
    if not 0 <= hand_version < 100:
        raise ValueError("tips pack: keep the hand-written version between 0 and 99")
    derived: list[dict[str, Any]] = []
    for o in sorted(_ending_offers(catalog, today, TIPS_ENDING_WITHIN_DAYS), key=lambda i: i["date"])[:2]:
        derived.append(o)
    free_intel = [
        it
        for it in intel.get("items", [])
        if it.get("status") == "active"
        and it.get("tier", card_intel.DEFAULT_TIER) == "free"
        and card_intel.is_active(it, today)
    ]
    free_intel.sort(key=lambda it: (it.get("last_confirmed") or "", it["id"]), reverse=True)
    derived += [
        {
            "id": it["id"],
            "title": it["title"],
            "body": it["body"],
            "url": None,
            "sources": it.get("sources", []),
        }
        for it in free_intel
    ]
    tips = []
    for d in derived[:TIPS_MAX_DERIVED]:
        url = d.get("url") or next(
            (u for u in (_https(s.get("url")) for s in d.get("sources", [])) if u), None
        )
        tip = {"id": f"derived-{d['id']}", "title": d["title"], "body": _short(d["body"]), "audience": "all"}
        if url:
            tip["url"] = url
        tip["derived"] = True
        tips.append(tip)
    return {
        **hand,
        "version": day_version(today) * 100 + hand_version,
        "items": tips + list(hand.get("items", [])),
    }


def load_catalog(path: Path = CATALOG_PATH) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def build(static: dict[str, dict[str, Any]], today: date) -> dict[str, dict[str, Any]]:
    """Static packs with the derived ones added and ``tips`` extended. Pure given the data files."""
    intel = card_intel.load_intel()
    catalog = load_catalog()
    out = dict(static)
    out["card_combos"] = card_combos_pack(intel, today)
    out["card_news"] = card_news_pack(intel, catalog, today)
    if "tips" in static:
        out["tips"] = tips_pack(static["tips"], intel, catalog, today)
    return out
