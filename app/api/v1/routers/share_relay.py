"""Share relay: the only way two phones exchange data (couple mode, split groups with friends).

The server stores and returns opaque ciphertext. It never sees a key, a name, an amount or who is in a
group: the phones encrypt every segment with a key that only travels inside an invite (QR, link or code),
and prove they hold it with an access token derived from that key (we keep only its SHA-256).
"""

import hashlib
import hmac
import re
import time
from collections import defaultdict, deque
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Header, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser, SessionDep
from app.core.errors import AppError, ForbiddenError, NotFoundError
from app.models.share_relay import ShareChannel, ShareObject

router = APIRouter(prefix="/share", tags=["share"])

CHANNEL_RE = re.compile(r"^[0-9a-f]{32}$")
TOKEN_RE = re.compile(r"^[0-9a-f]{64}$")
# <namespace>[/<32-hex id>]/<16-hex device>/<10-digit seq>.seg, the sync engine's segment names.
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}(/[0-9a-f]{32})?/[0-9a-f]{16}/[0-9]{10}\.seg$")
PREFIX_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}(/[0-9a-f]{32})?/$")

MAX_OBJECT_BYTES = 2 * 1024 * 1024
MAX_CHANNEL_OBJECTS = 20_000
MAX_CHANNEL_BYTES = 200 * 1024 * 1024

# Wrong tokens per user: ids and tokens are random, this only stops guessing at scale.
_MAX_MISSES, _WINDOW_S = 20, 3600
_misses: dict[str, deque[float]] = defaultdict(deque)


class TooLarge(AppError):
    status_code = 413
    code = "too_large"


class RateLimited(AppError):
    status_code = 429
    code = "rate_limited"


class NamesOut(BaseModel):
    names: list[str]


def _hash(token: str) -> str:
    return hashlib.sha256(bytes.fromhex(token)).hexdigest()


def _check_ids(channel: str, token: str | None) -> str:
    if not CHANNEL_RE.match(channel):
        raise AppError("Unknown share channel", code="bad_channel")
    if token is None or not TOKEN_RE.match(token):
        raise ForbiddenError("This share code is not valid", code="bad_token")
    return _hash(token)


def _guard(user_key: str) -> None:
    q = _misses[user_key]
    cutoff = time.monotonic() - _WINDOW_S
    while q and q[0] < cutoff:
        q.popleft()
    if len(q) >= _MAX_MISSES:
        raise RateLimited("Too many wrong share codes. Try again later.")


async def _channel(
    session: AsyncSession, channel: str, token_hash: str, user_key: str
) -> ShareChannel | None:
    """The channel, or None when nobody has written to it yet. A wrong token is refused."""
    _guard(user_key)
    row = await session.get(ShareChannel, channel)
    if row is not None and not hmac.compare_digest(row.token_hash, token_hash):
        _misses[user_key].append(time.monotonic())
        raise ForbiddenError("This share code is not valid", code="bad_token")
    return row


TokenHeader = Annotated[str | None, Header(alias="X-Share-Token")]


@router.get("/{channel}/objects", response_model=NamesOut)
async def list_objects(
    channel: str,
    user: CurrentUser,
    session: SessionDep,
    token: TokenHeader = None,
    prefix: Annotated[str, Query(max_length=80)] = "",
) -> NamesOut:
    th = _check_ids(channel, token)
    if prefix and not PREFIX_RE.match(prefix):
        raise AppError("Bad prefix")
    if await _channel(session, channel, th, str(user.id)) is None:
        return NamesOut(names=[])
    q = select(ShareObject.name).where(ShareObject.channel_id == channel)
    if prefix:
        q = q.where(ShareObject.name.startswith(prefix, autoescape=True))
    rows = await session.execute(q.order_by(ShareObject.name))
    return NamesOut(names=list(rows.scalars()))


@router.get("/{channel}/objects/{name:path}")
async def read_object(
    channel: str, name: str, user: CurrentUser, session: SessionDep, token: TokenHeader = None
) -> Response:
    th = _check_ids(channel, token)
    if not NAME_RE.match(name) or await _channel(session, channel, th, str(user.id)) is None:
        raise NotFoundError("No such object")
    obj = await session.get(ShareObject, (channel, name))
    if obj is None:
        raise NotFoundError("No such object")
    return Response(content=obj.data, media_type="application/octet-stream")


@router.put("/{channel}/objects/{name:path}", status_code=204)
async def write_object(
    channel: str,
    name: str,
    request: Request,
    user: CurrentUser,
    session: SessionDep,
    token: TokenHeader = None,
) -> Response:
    th = _check_ids(channel, token)
    if not NAME_RE.match(name):
        raise AppError("Bad object name", code="bad_name")
    body = await request.body()
    if not body:
        raise AppError("Empty object")
    if len(body) > MAX_OBJECT_BYTES:
        raise TooLarge("This change is too large to share.")
    # The first write creates the channel and fixes its token; later ones must match it.
    await session.execute(
        pg_insert(ShareChannel)
        .values(id=channel, token_hash=th)
        .on_conflict_do_nothing(index_elements=["id"])
    )
    row = await _channel(session, channel, th, str(user.id))
    assert row is not None
    old = await session.get(ShareObject, (channel, name))
    added_objects = 0 if old is not None else 1
    added_bytes = len(body) - (old.size if old is not None else 0)
    if (
        row.object_count + added_objects > MAX_CHANNEL_OBJECTS
        or row.byte_count + added_bytes > MAX_CHANNEL_BYTES
    ):
        raise TooLarge("This shared space is full.")
    stmt = pg_insert(ShareObject).values(channel_id=channel, name=name, data=body, size=len(body))
    await session.execute(
        stmt.on_conflict_do_update(
            index_elements=["channel_id", "name"],
            set_={"data": stmt.excluded.data, "size": stmt.excluded.size},
        )
    )
    await session.execute(
        update(ShareChannel)
        .where(ShareChannel.id == channel)
        .values(
            object_count=ShareChannel.object_count + added_objects,
            byte_count=ShareChannel.byte_count + added_bytes,
            last_write_at=datetime.now(UTC),
        )
    )
    await session.commit()
    return Response(status_code=204)


@router.delete("/{channel}", status_code=204)
async def delete_channel(
    channel: str, user: CurrentUser, session: SessionDep, token: TokenHeader = None
) -> Response:
    """Forget a whole log (after a household changed its code, or a group was closed). Needs the token."""
    th = _check_ids(channel, token)
    if await _channel(session, channel, th, str(user.id)) is not None:
        await session.execute(delete(ShareChannel).where(ShareChannel.id == channel))
        await session.commit()
    return Response(status_code=204)
