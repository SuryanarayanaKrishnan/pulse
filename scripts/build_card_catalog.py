#!/usr/bin/env python3
"""Validate data/cards/banks/*.json and merge into data/cards/catalog.json.

Usage: python scripts/build_card_catalog.py [--validate | --check]   (--validate: no write; --check fails if catalog.json is stale)
"""

from __future__ import annotations

import json
import re
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.services.card_art import validate_art  # noqa: E402
from app.services.rewards import parse_structure  # noqa: E402

BANKS = ROOT / "data" / "cards" / "banks"
OUT = ROOT / "data" / "cards" / "catalog.json"
ART = ROOT / "data" / "cards" / "art.json"
NETWORKS = {None, "visa", "mastercard", "amex", "unionpay"}
STATUS = {"active", "closed_to_new", "discontinued", "unverified"}
CONF = {"high", "medium", "low"}
SRC_KINDS = {"bank_page", "kfs", "tc_pdf", "aggregator", "community"}
FIELD_CONF = {"verified", "reported", "community", "unverified"}
# Comparison sites and forums are never an official source, whatever the entry says.
UNOFFICIAL_HOSTS = ("kredit.ae", "bankbazaar", "reddit.com", "cardsfinder", "wallet.ae")
OFFICIAL_KINDS = {"bank_page", "kfs", "tc_pdf"}
ID_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def validate(card: dict, issuer: str) -> list[str]:
    errs: list[str] = []
    cid = card.get("id", "?")

    def need(cond: bool, msg: str) -> None:
        if not cond:
            errs.append(f"{cid}: {msg}")

    need(bool(ID_RE.match(str(card.get("id", "")))), "bad id")
    need(card.get("issuer") == issuer, "issuer mismatch with file")
    need(bool(card.get("name")), "name missing")
    need(card.get("network") in NETWORKS, "bad network")
    need(card.get("status") in STATUS, "bad status")
    need(card.get("confidence") in CONF, "bad confidence")
    for k in ("annual_fee_minor", "joining_fee_minor", "min_salary_minor"):
        v = card.get(k)
        need(v is None or (isinstance(v, int) and v >= 0), f"{k} must be int fils or null")
    try:
        parse_structure(card.get("reward_structure") or {})
    except Exception as e:  # noqa: BLE001
        errs.append(f"{cid}: reward_structure invalid: {e}")
    srcs = card.get("sources") or []
    need(len(srcs) > 0, "needs at least one source")
    for s in srcs:
        need(s.get("kind") in SRC_KINDS, f"bad source kind {s.get('kind')}")
        need(str(s.get("url", "")).startswith("https://"), "source url must be https")
        need(bool(DATE_RE.match(str(s.get("verified_on", "")))), "source verified_on must be YYYY-MM-DD")
    for s in srcs:
        if s.get("kind") in OFFICIAL_KINDS and any(
            h in str(s.get("url", "")).lower() for h in UNOFFICIAL_HOSTS
        ):
            errs.append(f"{cid}: {s['url']} is a comparison site or forum, not an official source")
    for fld, lvl in (card.get("field_confidence") or {}).items():
        need(lvl in FIELD_CONF, f"field_confidence[{fld}] must be one of {sorted(FIELD_CONF)}")
    wo = card.get("welcome_offer")
    if wo is not None:
        need(bool(str(wo.get("text", "")).strip()), "welcome_offer needs text")
        vu = wo.get("valid_until")
        need(vu is None or bool(DATE_RE.match(str(vu))), "welcome_offer valid_until must be YYYY-MM-DD")
        su, vo = wo.get("source_url"), wo.get("verified_on")
        if su is not None or vo is not None:
            need(str(su or "").startswith("https://"), "welcome_offer source_url must be https")
            need(
                not any(h in str(su or "").lower() for h in UNOFFICIAL_HOSTS),
                "welcome_offer source_url is a comparison site or forum, not an official source",
            )
            need(bool(DATE_RE.match(str(vo or ""))), "welcome_offer verified_on must be YYYY-MM-DD")
            need(
                any(x.get("url") == su for x in srcs),
                "welcome_offer source_url must also be listed in the card's sources",
            )
        else:
            # An offer with no source of its own rides on a card-level official check.
            need(
                card.get("confidence") == "high",
                "welcome_offer needs its own source_url + verified_on (or a high-confidence card)",
            )
    for n in (wo or {}).get("cancel_notes") or []:
        # What the bank itself says about closing the card. Never a guess: each
        # note carries its own verbatim quote, official page and check date.
        need(bool(str(n.get("text", "")).strip()), "cancel_notes entry needs text")
        need(bool(str(n.get("quote", "")).strip()), "cancel_notes entry needs the bank's quote")
        nu = str(n.get("source_url", ""))
        need(nu.startswith("https://"), "cancel_notes source_url must be https")
        need(
            not any(h in nu.lower() for h in UNOFFICIAL_HOSTS),
            "cancel_notes source_url is a comparison site or forum, not an official source",
        )
        need(
            any(x.get("url") == nu and x.get("kind") in OFFICIAL_KINDS for x in srcs),
            "cancel_notes source_url must be an official source listed in the card's sources",
        )
        need(
            bool(DATE_RE.match(str(n.get("verified_on", "")))), "cancel_notes verified_on must be YYYY-MM-DD"
        )
    fw = card.get("fee_waiver")
    if fw is not None:
        # A waiver rule is either unsourced (the app then says "not confirmed") or carries its own
        # official source, a verbatim quote and the day a person read it. Never half of that.
        su, q, vo = fw.get("source_url"), fw.get("quote"), fw.get("verified_on")
        if any(x is not None for x in (su, q, vo)):
            need(str(su or "").startswith("https://"), "fee_waiver source_url must be https")
            need(
                not any(h in str(su or "").lower() for h in UNOFFICIAL_HOSTS),
                "fee_waiver source_url is a comparison site or forum, not an official source",
            )
            need(bool(str(q or "").strip()), "fee_waiver needs the bank's verbatim quote")
            need(bool(DATE_RE.match(str(vo or ""))), "fee_waiver verified_on must be YYYY-MM-DD")
            need(
                any(x.get("url") == su and x.get("kind") in OFFICIAL_KINDS for x in srcs),
                "fee_waiver source_url must be an official source listed in the card's sources",
            )
    if card.get("confidence") == "high":
        need(
            any(s.get("kind") in {"bank_page", "kfs", "tc_pdf"} for s in srcs),
            "high confidence needs an official source",
        )
    return errs


def build() -> tuple[dict, list[str]]:
    cards: list[dict] = []
    errs: list[str] = []
    art = json.loads(ART.read_text()) if ART.exists() else {}
    seen: set[str] = set()
    for f in sorted(BANKS.glob("*.json")):
        data = json.loads(f.read_text())
        for c in data["cards"]:
            errs += validate(c, data["issuer"])
            if c.get("id") in seen:
                errs.append(f"{c.get('id')}: duplicate id")
            seen.add(c.get("id"))
            c.pop("art", None)
            errs += validate_art(art.get(c.get("id")), c)
            if c.get("id") in art:
                c["art"] = art[c["id"]]
            cards.append(c)
    cards.sort(key=lambda c: c["id"])
    newest = max((s["verified_on"] for c in cards for s in c.get("sources", [])), default=str(date.today()))
    return {
        "schema_version": 1,
        "catalog_version": newest,
        "currency": "AED",
        "count": len(cards),
        "cards": cards,
    }, errs


def check_stacking(catalog: dict) -> list[str]:
    path = ROOT / "data" / "cards" / "stacking.json"
    ids = {c["id"] for c in catalog["cards"]}
    errs = []
    for m in json.loads(path.read_text())["merchants"]:
        for p in m.get("plays", []):
            if p.get("card_id") not in ids:
                errs.append(f"stacking {m['id']}: unknown card_id {p.get('card_id')}")
    return errs


def main() -> int:
    catalog, errs = build()
    errs += check_stacking(catalog)
    if "--validate" in sys.argv:
        print("\n".join(errs) or f"ok: {catalog['count']} cards")
        return 1 if errs else 0
    if errs:
        print("\n".join(errs))
        return 1
    text = json.dumps(catalog, indent=1, ensure_ascii=False) + "\n"
    if "--check" in sys.argv:
        return 0 if OUT.exists() and OUT.read_text() == text else (print("catalog.json is stale") or 1)
    OUT.write_text(text)
    print(f"wrote {catalog['count']} cards, version {catalog['catalog_version']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
