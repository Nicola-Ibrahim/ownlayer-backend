"""Identity user table used by shared Hub schema foreign keys."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from shared.infra.persistence.base import Base, utc_now


class UserRow(Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("security_version >= 1", name="security_version_positive"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    username: Mapped[str] = mapped_column(String(100), unique=True)
    display_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    security_version: Mapped[int] = mapped_column(Integer, default=1)
