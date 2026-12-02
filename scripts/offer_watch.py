#!/usr/bin/env python3
"""Offer/terms change watcher for the UAE card catalog (stdlib only, free to run on GitHub Actions).

For every official source URL (bank_page / kfs / tc_pdf) in data/cards/catalog.json it:
  1. fetches the page politely (robots.txt respected, identifying User-Agent, >= 3 s between hits per host),
  2. reduces it to "signal lines" (fees, cashback/points rates, welcome bonus, validity dates),
  3. diffs them against the stored snapshot in data/cards/snapshots/,
  4. writes data/cards/offers_feed.json (changes + offers expiring soon) for the app's "new offer" alerts,
  5. exits 0 always (a changed page is information, not a failure); prints a markdown summary.

Pages that are JavaScript-rendered return little static text; they are flagged `thin` instead of
producing false "removed" diffs. A human (or the research thread) then re-verifies the card and
updates data/cards/banks/*.json - the watcher never edits the catalog itself.

Usage: python scripts/offer_watch.py [--limit N] [--offline-dir DIR]
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from datetime import UTC, date, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path

try:
    from protego import Protego
except ImportError:  # the daily workflow installs it; without it the stdlib reader is the fallback
    Protego = None

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "data" / "cards" / "catalog.json"
SNAP_DIR = ROOT / "data" / "cards" / "snapshots"
CLAIMS = ROOT / "data" / "cards" / "claims.json"
FEED = ROOT / "data" / "cards" / "offers_feed.json"
UA = "PulseOfferWatch/1.0 (+https://github.com/SuryanarayanaKrishnan/pulse; low-rate, robots.txt respected)"
OFFICIAL = {"bank_page", "kfs", "tc_pdf"}
MIN_GAP_S = 3.0
THIN_CHARS = 400
EXPIRY_WINDOW_DAYS = 14

SIGNAL = re.compile(
    r"(annual fee|joining fee|welcome|bonus|cash ?back|reward|miles|points|%|aed\s?[\d,]+|waive|"
    r"free for|valid (until|till|through)|offer ends|until \d|expires?|minimum (salary|income)|lounge|complimentary)",
    re.I,
)
DATE_PATTERNS = [
    (
        re.compile(
            r"(\d{1,2})(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?,?\s+(20\d\d)",
            re.I,
        ),
        "dmy",
    ),
    (
        re.compile(
            r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(20\d\d)",
            re.I,
        ),
        "mdy",
    ),
    (re.compile(r"(20\d\d)-(\d\d)-(\d\d)"), "iso"),
]
MONTHS = {
    m: i + 1
    for i, m in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
    )
}


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):  # noqa: ANN001
        if tag in ("script", "style", "noscript", "svg"):
            self._skip += 1
        if tag in ("p", "div", "li", "tr", "br", "h1", "h2", "h3", "h4", "section"):
            self.parts.append("\n")

    def handle_endtag(self, tag):  # noqa: ANN001
        if tag in ("script", "style", "noscript", "svg") and self._skip:
            self._skip -= 1

    def handle_data(self, data):  # noqa: ANN001
        if not self._skip:
            self.parts.append(data)


def signal_lines(raw_html: str) -> list[str]:
    p = _Text()
    p.feed(raw_html)
    text = html.unescape("".join(p.parts))
    out: list[str] = []
    for line in text.splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if 6 <= len(line) <= 400 and SIGNAL.search(line) and line not in out:
            out.append(line)
    return out


def parse_dates(line: str) -> list[date]:
    found: list[date] = []
    for rx, kind in DATE_PATTERNS:
        for m in rx.finditer(line):
            try:
                if kind == "dmy":
                    found.append(date(int(m[3]), MONTHS[m[2][:3].lower()], int(m[1])))
                elif kind == "mdy":
                    found.append(date(int(m[3]), MONTHS[m[1][:3].lower()], int(m[2])))
                else:
                    found.append(date(int(m[1]), int(m[2]), int(m[3])))
            except ValueError:
                continue
    return found


def expiring(lines: list[str], today: date, window: int = EXPIRY_WINDOW_DAYS) -> list[dict]:
    hits = []
    for ln in lines:
        if not re.search(r"valid|until|till|ends?|expires?|offer period|promotion", ln, re.I):
            continue
        for d in parse_dates(ln):
            if today <= d <= today + timedelta(days=window):
                hits.append({"line": ln, "date": d.isoformat(), "days_left": (d - today).days})
    return hits


def diff_lines(old: list[str], new: list[str]) -> dict[str, list[str]]:
    so, sn = set(old), set(new)
    return {"added": [x for x in new if x not in so], "removed": [x for x in old if x not in sn]}


class _Robots:
    """One host's robots.txt, read once and judged two ways.

    Protego follows the standard (RFC 9309: wildcards, `$`, longest match wins). Python's
    stdlib reader does not, and it blocks pages the bank actually allows. The stdlib verdict
    is only counted so the daily report shows how many pages the switch unblocked; a page is
    fetched only when protego allows it. Nothing here works around a disallow.
    """

    def __init__(self, base: str) -> None:
        self.std = urllib.robotparser.RobotFileParser(base + "/robots.txt")
        self.protego = None
        text = None
        self.deny_all = False
        try:
            req = urllib.request.Request(base + "/robots.txt", headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310  https only
                text = r.read(1_000_000).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            # A site that answers its robots.txt with 401/403 is refusing us: stay away (same as the
            # stdlib reader). Other errors (404, timeouts): only an explicit disallow blocks us.
            self.deny_all = e.code in (401, 403)
            text = None
        except Exception:  # noqa: BLE001
            text = None
        if text is not None:
            self.std.parse(text.splitlines())
            if Protego is not None:
                self.protego = Protego.parse(text)
        else:
            self.std.parse([])

    def allowed(self, url: str) -> bool:
        if self.deny_all:
            return False
        if self.protego is not None:
            return bool(self.protego.can_fetch(url, UA))
        return self.std.can_fetch(UA, url)

    def stdlib_allowed(self, url: str) -> bool:
        return not self.deny_all and self.std.can_fetch(UA, url)


ROBOTS_STATS = {"checked": 0, "blocked": 0, "stdlib_would_block": 0, "unblocked_by_protego": 0}


def robots_ok(url: str, cache: dict[str, _Robots]) -> bool:
    u = urllib.parse.urlsplit(url)
    base = f"{u.scheme}://{u.netloc}"
    rp = cache.get(base)
    if rp is None:
        rp = cache[base] = _Robots(base)
    try:
        ok = rp.allowed(url)
        std_ok = rp.stdlib_allowed(url)
    except Exception:  # noqa: BLE001
        return True
    ROBOTS_STATS["checked"] += 1
    ROBOTS_STATS["blocked"] += 0 if ok else 1
    ROBOTS_STATS["stdlib_would_block"] += 0 if std_ok else 1
    ROBOTS_STATS["unblocked_by_protego"] += 1 if (ok and not std_ok) else 0
    return ok


def fetch(url: str) -> tuple[int, str]:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,application/pdf;q=0.5"})
    with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310  https only (catalog validated)
        body = r.read(3_000_000)
        ctype = r.headers.get("Content-Type", "")
    if "pdf" in ctype.lower() or url.lower().endswith(".pdf"):
        return r.status, "PDFSHA256:" + hashlib.sha256(body).hexdigest()  # PDFs: any byte change is a change
    return r.status, body.decode("utf-8", "replace")


def snap_path(url: str) -> Path:
    return SNAP_DIR / (hashlib.sha1(url.encode()).hexdigest()[:16] + ".json")


def watch_targets(catalog: dict, claims: list[dict] | None = None) -> dict[str, list[str]]:
    targets: dict[str, list[str]] = {}
    for cl in claims or []:  # official pages that a combo or a saving figure leans on
        if cl.get("evidence") == "official":
            targets.setdefault(cl["source_url"], []).append("claim:" + cl["id"])
    for c in catalog["cards"]:
        if c.get("status") in ("discontinued",):
            continue
        for s in c.get("sources", []):
            if s["kind"] in OFFICIAL:
                targets.setdefault(s["url"], []).append(c["id"])
    return targets


def catalog_expiries(catalog: dict, today: date) -> list[dict]:
    out = []
    for c in catalog["cards"]:
        vu = (c.get("welcome_offer") or {}).get("valid_until")
        if vu:
            try:
                d = date.fromisoformat(vu)
            except ValueError:
                continue
            if today <= d <= today + timedelta(days=EXPIRY_WINDOW_DAYS):
                out.append({"card_id": c["id"], "valid_until": vu, "days_left": (d - today).days})
    return out


STATUS = ROOT / "data" / "packs" / "source_status.json"


def blocked_urls(errors: list[dict]) -> set[str]:
    """Pages the bank's site refused us (robots.txt or HTTP 401/403), as opposed to ones that just failed."""
    return {
        e["url"]
        for e in errors
        if "disallowed by robots.txt" in e["error"]
        or "HTTP Error 403" in e["error"]
        or "HTTP Error 401" in e["error"]
        or e["error"] in ("http 403", "http 401")
    }


def build_source_status(
    prev: dict,
    catalog: dict,
    targets: list[tuple[str, list[str]]],
    read_ok: set[str],
    changes: list[dict],
    today: date,
    blocked: set[str] | None = None,
) -> dict:
    """What the phone needs to label each card fact: when did we last read the bank's own page, and did it change.

    Per card: ``read_on`` = last day a watched official page for the card was read OK (kept from the last
    run when today's read failed), ``status`` = ``ok`` | ``changed`` (an official page changed and nobody has
    re-verified the card since) | ``unreadable`` (a watched page could not be read today) | ``blocked`` (every
    unread page was refused by the bank's site: robots.txt or a 403; ``blocked_since`` = first day seen, so the
    phone can ask for a manual check).
    """
    old = prev.get("cards", {})
    changed_on: dict[str, str] = {}
    for ch in changes:
        if "added" in ch or "removed" in ch:
            for cid in ch["card_ids"]:
                changed_on[cid] = ch["detected_on"]
    pages: dict[str, list[str]] = {}
    for url, ids in targets:
        for cid in ids:
            if not cid.startswith("claim:"):
                pages.setdefault(cid, []).append(url)
    verified = {
        c["id"]: max((s["verified_on"] for s in c.get("sources", []) if s.get("verified_on")), default="")
        for c in catalog["cards"]
    }
    cards: dict[str, dict] = {}
    for cid, urls in sorted(pages.items()):
        prev_c = old.get(cid, {})
        read_all = all(u in read_ok for u in urls)
        read_on = today.isoformat() if any(u in read_ok for u in urls) else prev_c.get("read_on")
        ch = changed_on.get(cid) or prev_c.get("changed_on")
        # A change stays flagged until the card's sources were re-verified on or after that day.
        flagged = bool(ch) and verified.get(cid, "") < ch
        unread = [u for u in urls if u not in read_ok]
        is_blocked = bool(unread) and all(u in (blocked or set()) for u in unread)
        status = "changed" if flagged else ("ok" if read_all else ("blocked" if is_blocked else "unreadable"))
        entry: dict = {"status": status}
        if status == "blocked":
            entry["blocked_since"] = prev_c.get("blocked_since") or today.isoformat()
        if read_on:
            entry["read_on"] = read_on
        if flagged:
            entry["changed_on"] = ch
        cards[cid] = entry
    return {"cards": cards}


def write_source_status(
    catalog: dict,
    targets: list,
    read_ok: set[str],
    changes: list[dict],
    today: date,
    blocked: set[str] | None = None,
) -> None:
    prev = json.loads(STATUS.read_text()) if STATUS.exists() else {"version": 0, "cards": {}}
    new = build_source_status(prev, catalog, targets, read_ok, changes, today, blocked)
    if new["cards"] == prev.get("cards"):
        return
    version = max(int(today.strftime("%Y%m%d")), prev.get("version", 0) + 1)
    STATUS.write_text(json.dumps({"version": version, **new}, indent=1, ensure_ascii=False) + "\n")


def main(argv: list[str]) -> int:
    limit = int(argv[argv.index("--limit") + 1]) if "--limit" in argv else None
    offline = Path(argv[argv.index("--offline-dir") + 1]) if "--offline-dir" in argv else None
    catalog = json.loads(CATALOG.read_text())
    today = datetime.now(UTC).date()
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    claims = json.loads(CLAIMS.read_text())["claims"] if CLAIMS.exists() else []
    targets = list(watch_targets(catalog, claims).items())[:limit]
    robots: dict[str, _Robots] = {}
    last_hit: dict[str, float] = {}
    changes, errors, thin = [], [], []
    read_ok: set[str] = set()

    for url, card_ids in targets:
        host = urllib.parse.urlsplit(url).netloc
        try:
            if offline:
                raw = (offline / (hashlib.sha1(url.encode()).hexdigest()[:16] + ".html")).read_text()
            else:
                if not robots_ok(url, robots):
                    errors.append({"url": url, "error": "disallowed by robots.txt"})
                    continue
                wait = MIN_GAP_S - (time.monotonic() - last_hit.get(host, 0))
                if wait > 0:
                    time.sleep(wait)
                status, raw = fetch(url)
                last_hit[host] = time.monotonic()
                if status != 200:
                    errors.append({"url": url, "error": f"http {status}"})
                    continue
            # A PDF is one 'line': its file hash, so a changed PDF shows up as a diff.
            lines = [raw] if raw.startswith("PDFSHA256:") else signal_lines(raw)
        except Exception as e:  # noqa: BLE001
            errors.append({"url": url, "error": str(e)[:200]})
            continue
        sp = snap_path(url)
        old = json.loads(sp.read_text()) if sp.exists() else None
        if not raw.startswith("PDFSHA256:") and (len(raw) < THIN_CHARS or not lines):
            thin.append(url)
            continue
        read_ok.add(url)
        if old is not None:
            d = diff_lines(old["lines"], lines)
            if d["added"] or d["removed"]:
                changes.append({"url": url, "card_ids": card_ids, "detected_on": today.isoformat(), **d})
        sp.write_text(
            json.dumps(
                {"url": url, "fetched_on": today.isoformat(), "lines": lines}, indent=1, ensure_ascii=False
            )
        )
        for ex in expiring(lines, today):
            changes.append(
                {"url": url, "card_ids": card_ids, "detected_on": today.isoformat(), "expiring": ex}
            )

    feed = {
        "generated_on": today.isoformat(),
        "changes": changes,
        "catalog_welcome_offers_expiring": catalog_expiries(catalog, today),
        "thin_pages": thin,
        "errors": errors,
    }
    if not offline and limit is None:
        write_source_status(catalog, targets, read_ok, changes, today, blocked_urls(errors))
    FEED.write_text(json.dumps(feed, indent=1, ensure_ascii=False) + "\n")
    print(
        f"## Offer watch {today}\n- pages checked: {len(targets)}\n- changes: {len(changes)}\n- thin/JS pages: {len(thin)}\n- errors: {len(errors)}"
    )
    if ROBOTS_STATS["checked"]:
        print(
            f"- robots.txt: {ROBOTS_STATS['blocked']} blocked by the standard reader"
            f" (the old reader would block {ROBOTS_STATS['stdlib_would_block']};"
            f" {ROBOTS_STATS['unblocked_by_protego']} pages unblocked by the switch)"
        )
    for c in changes[:40]:
        print(f"\n### {', '.join(c['card_ids'])}\n{c['url']}")
        for x in c.get("added", [])[:6]:
            print(f"+ {x}")
        for x in c.get("removed", [])[:6]:
            print(f"- {x}")
        if "expiring" in c:
            print(f"! expiring in {c['expiring']['days_left']}d: {c['expiring']['line']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
