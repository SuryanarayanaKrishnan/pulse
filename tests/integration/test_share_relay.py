"""The share relay against a real database: two different users exchange ciphertext through one channel."""

import hashlib
import os

import pytest
from sqlalchemy import func, select

from app.api.v1.routers import share_relay
from app.models.share_relay import ShareChannel, ShareObject


@pytest.fixture(autouse=True)
def _fresh_throttle():
    share_relay._misses.clear()
    yield
    share_relay._misses.clear()


def new_channel() -> tuple[str, str]:
    return os.urandom(16).hex(), os.urandom(32).hex()


NAME = "split/" + "ab" * 8 + "/0000000001.seg"


async def put(api, ch, tok, name, data: bytes):
    return await api.c.put(
        f"/v1/share/{ch}/objects/{name}",
        content=data,
        headers={**api.h, "X-Share-Token": tok, "Content-Type": "application/octet-stream"},
    )


async def get(api, ch, tok, path, **kw):
    return await api.c.get(f"/v1/share/{ch}{path}", headers={**api.h, "X-Share-Token": tok}, **kw)


async def test_two_users_share_through_one_channel(new_user, sessionmaker_) -> None:
    a, b = new_user(), new_user()
    ch, tok = new_channel()
    # Nothing there yet: listing is empty, not an error (the friend may join before the first push).
    r = await get(b, ch, tok, "/objects")
    assert r.status_code == 200 and r.json() == {"names": []}

    blob = os.urandom(300)
    assert (await put(a, ch, tok, NAME, blob)).status_code == 204
    other = "split/" + "cd" * 8 + "/0000000001.seg"
    assert (await put(b, ch, tok, other, b"\x01\x02")).status_code == 204

    r = await get(b, ch, tok, "/objects", params={"prefix": "split/"})
    assert r.json() == {"names": [NAME, other]}
    r = await get(b, ch, tok, f"/objects/{NAME}")
    assert r.status_code == 200 and r.content == blob
    assert (await get(a, ch, tok, "/objects/split/" + "ee" * 8 + "/0000000009.seg")).status_code == 404

    # A retry replaces with the same name; counters stay right.
    assert (await put(a, ch, tok, NAME, blob[:100])).status_code == 204
    async with sessionmaker_() as s:
        row = await s.get(ShareChannel, ch)
        assert row is not None
        assert (row.object_count, row.byte_count) == (2, 102)
        # The server keeps only a hash of the token, never the token or anything readable.
        assert row.token_hash == hashlib.sha256(bytes.fromhex(tok)).hexdigest()
        assert tok not in row.token_hash


async def test_wrong_token_is_refused(new_user) -> None:
    a, c = new_user(), new_user()
    ch, tok = new_channel()
    await put(a, ch, tok, NAME, b"x")
    _, wrong = new_channel()
    assert (await get(c, ch, wrong, "/objects")).status_code == 403
    assert (await get(c, ch, wrong, f"/objects/{NAME}")).status_code == 403
    assert (await put(c, ch, wrong, NAME, b"overwrite")).status_code == 403
    assert (await get(a, ch, tok, f"/objects/{NAME}")).content == b"x"
    assert (await get(c, ch, "nothex", "/objects")).status_code == 403


async def test_names_and_sizes_are_checked(new_user, monkeypatch) -> None:
    a = new_user()
    ch, tok = new_channel()
    for bad in ["../x.seg", "split/zz/0000000001.seg", "Split/" + "ab" * 8 + "/0000000001.seg"]:
        assert (await put(a, ch, tok, bad, b"x")).status_code in (400, 404)
    assert (await put(a, ch, tok, NAME, b"")).status_code == 400
    monkeypatch.setattr(share_relay, "MAX_OBJECT_BYTES", 10)
    assert (await put(a, ch, tok, NAME, b"x" * 11)).status_code == 413
    assert (await a.c.get(f"/v1/share/{ch}/objects", headers={"X-Share-Token": tok})).status_code == 401


async def test_guessing_tokens_is_throttled(new_user) -> None:
    a, c = new_user(), new_user()
    ch, tok = new_channel()
    await put(a, ch, tok, NAME, b"x")
    for _ in range(share_relay._MAX_MISSES):
        await get(c, ch, new_channel()[1], "/objects")
    assert (await get(c, ch, tok, "/objects")).status_code == 429


async def test_delete_channel_needs_the_token(new_user, sessionmaker_) -> None:
    a, c = new_user(), new_user()
    ch, tok = new_channel()
    await put(a, ch, tok, NAME, b"x")
    r = await c.c.delete(f"/v1/share/{ch}", headers={**c.h, "X-Share-Token": new_channel()[1]})
    assert r.status_code == 403
    r = await a.c.delete(f"/v1/share/{ch}", headers={**a.h, "X-Share-Token": tok})
    assert r.status_code == 204
    async with sessionmaker_() as s:
        assert await s.get(ShareChannel, ch) is None
        n = await s.scalar(select(func.count()).select_from(ShareObject).where(ShareObject.channel_id == ch))
        assert n == 0


async def test_plaintext_split_and_household_routes_are_gone(new_user) -> None:
    a = new_user()
    for path in ["/v1/splits/groups", "/v1/households", "/v1/splits/settlements/awaiting-confirmation"]:
        assert (await a.get(path)).status_code == 404
    assert (await a.post("/v1/splits/groups", {"name": "x"})).status_code in (404, 405)
