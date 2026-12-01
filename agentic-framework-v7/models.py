from datetime import datetime

from sqlalchemy import DateTime, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

class Base(DeclarativeBase):
    pass

class Agent(Base):
    __tablename__ = "agents"

    name: Mapped[str]= mapped_column(
        String(100),
        primary_key = True
    )

    url: Mapped[str] = mapped_column(
        Text,
        nullable=False
    )

    capabilities: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False
    )

    last_seen: Mapped[str] = mapped_column(
        DateTime(timezone=True),
        server_default=func.current_timestamp()
    )
