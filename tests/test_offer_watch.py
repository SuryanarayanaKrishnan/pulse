import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import offer_watch as ow  # noqa: E402

HTML = """<html><script>var x='AED 99 cashback'</script><body><h1>Cashback Card</h1>
<p>Annual fee: AED 199, waived with AED 10,000 spend</p><p>Welcome offer valid until 31 December 2026</p>
<p>Totally unrelated marketing sentence here.</p></body></html>"""


def test_signal_lines_skip_scripts_and_noise():
    lines = ow.signal_lines(HTML)
    assert any("Annual fee" in x for x in lines)
    assert not any("unrelated" in x for x in lines)
    assert not any("var x" in x for x in lines)


def test_diff_and_expiry():
    d = ow.diff_lines(["a 5%", "b 3%"], ["a 5%", "c 7%"])
    assert d == {"added": ["c 7%"], "removed": ["b 3%"]}
    hits = ow.expiring(ow.signal_lines(HTML), date(2026, 12, 20))
    assert hits and hits[0]["days_left"] == 11


def test_parse_dates_formats():
    assert ow.parse_dates("until 5th Jan 2027") == [date(2027, 1, 5)]
    assert ow.parse_dates("ends December 31, 2026") == [date(2026, 12, 31)]
    assert ow.parse_dates("2026-11-30") == [date(2026, 11, 30)]


def _catalog(verified="2026-11-01"):
    return {"cards": [{"id": "a", "sources": [{"verified_on": verified}]}, {"id": "b", "sources": []}]}


def test_source_status_read_changed_unreadable():
    today = date(2026, 12, 6)
    targets = [("u1", ["a", "claim:x"]), ("u2", ["b"])]
    prev = {"cards": {"b": {"status": "ok", "read_on": "2026-11-29"}}}
    changes = [{"url": "u1", "card_ids": ["a"], "detected_on": "2026-12-06", "added": ["x"], "removed": []}]
    out = ow.build_source_status(prev, _catalog(), targets, {"u1"}, changes, today)["cards"]
    assert out["a"] == {"status": "changed", "read_on": "2026-12-06", "changed_on": "2026-12-06"}
    # u2 failed today: keep the last good read date, flag as unreadable
    assert out["b"] == {"status": "unreadable", "read_on": "2026-11-29"}
    assert "claim:x" not in out


def test_source_status_change_clears_after_reverify():
    prev = {"cards": {"a": {"status": "changed", "read_on": "2026-12-06", "changed_on": "2026-12-06"}}}
    out = ow.build_source_status(
        prev, _catalog("2026-12-08"), [("u1", ["a"])], {"u1"}, [], date(2026, 12, 9)
    )["cards"]
    assert out["a"] == {"status": "ok", "read_on": "2026-12-09"}


def test_robots_protego_reads_wildcards_the_stdlib_reader_gets_wrong(monkeypatch):
    import io

    import pytest

    pytest.importorskip("protego")
    robots_txt = "User-agent: *\nDisallow: /*?\nDisallow: /private/\nAllow: /en/personal/cards/\n"

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(ow.urllib.request, "urlopen", lambda *a, **k: _Resp(robots_txt.encode()))
    cache: dict = {}
    ow.ROBOTS_STATS.update(checked=0, blocked=0, stdlib_would_block=0, unblocked_by_protego=0)
    # Allowed card page: the longest matching rule (Allow) wins.
    assert ow.robots_ok("https://bank.example/en/personal/cards/gold.aspx", cache) is True
    # A real disallow stays disallowed.
    assert ow.robots_ok("https://bank.example/private/x", cache) is False
    # A query string hits the wildcard rule (the stdlib reader would let it through): blocked.
    assert ow.robots_ok("https://bank.example/other?x=1", cache) is False
    assert ow.ROBOTS_STATS["checked"] == 3
    assert ow.ROBOTS_STATS["blocked"] == 2


def test_source_status_blocked_when_the_bank_refuses_us():
    today = date(2026, 12, 6)
    targets = [("u1", ["a"]), ("u2", ["b"]), ("u3", ["c"])]
    errors = [
        {"url": "u1", "error": "HTTP Error 403: Forbidden"},
        {"url": "u2", "error": "<urlopen error timed out>"},
        {"url": "u3", "error": "disallowed by robots.txt"},
    ]
    blocked = ow.blocked_urls(errors)
    assert blocked == {"u1", "u3"}
    prev = {"cards": {"a": {"status": "blocked", "blocked_since": "2026-12-01"}}}
    cat = {"cards": [{"id": x, "sources": []} for x in "abc"]}
    out = ow.build_source_status(prev, cat, targets, set(), [], today, blocked)["cards"]
    assert out["a"] == {"status": "blocked", "blocked_since": "2026-12-01"}  # first day kept
    assert out["b"]["status"] == "unreadable"  # a timeout is not a refusal
    assert out["c"] == {"status": "blocked", "blocked_since": "2026-12-06"}


def test_robots_403_means_stay_away(monkeypatch):
    import urllib.error

    def boom(*a, **k):
        raise urllib.error.HTTPError("https://bank.example/robots.txt", 403, "Forbidden", {}, None)

    monkeypatch.setattr(ow.urllib.request, "urlopen", boom)
    assert ow.robots_ok("https://bank.example/en/card", {}) is False

    # 404 means "no robots.txt": allowed.
    def gone(*a, **k):
        raise urllib.error.HTTPError("https://bank.example/robots.txt", 404, "Not Found", {}, None)

    monkeypatch.setattr(ow.urllib.request, "urlopen", gone)
    assert ow.robots_ok("https://bank2.example/en/card", {}) is True
