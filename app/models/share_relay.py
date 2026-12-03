from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Integer, LargeBinary, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class ShareChannel(Base):
    """One end-to-end encrypted log shared between phones (a couple's household or a split group).

    The server cannot read anything in it. ``id`` is a random 128-bit id the phones made; ``token_hash`` is
    a SHA-256 of an access token the phones derive from the channel key, so knowing the id alone is not
    enough to read or write. The key itself never reaches us.
    """

    __tablename__ = "share_channels"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64))
    object_count: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    byte_count: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_write_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ShareObject(Base):
    """One encrypted segment of a channel's log: opaque bytes named like ``split/<device>/<seq>.seg``."""

    __tablename__ = "share_objects"

    channel_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("share_channels.id", ondelete="CASCADE"), primary_key=True
    )
    name: Mapped[str] = mapped_column(String(200), primary_key=True)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    size: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
