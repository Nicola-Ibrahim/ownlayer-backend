"""Identity session table mappings."""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from shared.infra.persistence.base import Base
from shared.infra.persistence.identity.session import SessionRow

__all__ = ["LoginThrottleRow", "SessionRow"]


class LoginThrottleRow(Base):
    __tablename__ = "login_throttles"
    __table_args__ = (CheckConstraint("failed_attempts >= 0", name="failed_attempts"),)

    username_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0)
    window_started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
