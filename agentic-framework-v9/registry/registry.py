"""PostgreSQL agent registry: upserts, heartbeat, and healthy discovery."""
import os
from datetime import datetime, timedelta, timezone
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel
from sqlalchemy import DateTime, String, Text, create_engine, func, select, text
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

engine = create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)


class Base(DeclarativeBase):
    pass


class Agent(Base):
    __tablename__ = "agents"
    name: Mapped[str] = mapped_column(String(100), primary_key=True)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    capabilities: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AgentRegistration(BaseModel):
    name: str
    url: str
    capabilities: list[str]


def get_session():
    with Session(engine) as session:
        yield session


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Educational shortcut. Real applications use schema migrations (e.g. Alembic).
    Base.metadata.create_all(engine)
    yield


app = FastAPI(lifespan=lifespan)


@app.get("/health")
def health(session: Session = Depends(get_session)):
    session.execute(text("SELECT 1"))
    return {"status": "healthy"}


@app.get("/agents")
def list_agents(session: Session = Depends(get_session)):
    agents = session.scalars(select(Agent)).all()
    return [{"name": a.name, "url": a.url, "capabilities": a.capabilities, "last_seen": a.last_seen} for a in agents]


@app.post("/register")
def register(reg: AgentRegistration, session: Session = Depends(get_session)):
    stmt = insert(Agent).values(name=reg.name, url=reg.url, capabilities=reg.capabilities)
    stmt = stmt.on_conflict_do_update(
        index_elements=["name"],
        set_={"url": reg.url, "capabilities": reg.capabilities, "last_seen": func.now()},
    )
    session.execute(stmt)
    session.commit()
    return {"status": "registered", "name": reg.name}


@app.post("/heartbeat/{agent_name}")
def heartbeat(agent_name: str, session: Session = Depends(get_session)):
    agent = session.get(Agent, agent_name)
    if agent is None:
        raise HTTPException(404, "Agent not registered")
    agent.last_seen = datetime.now(timezone.utc)
    session.commit()
    return {"status": "ok"}


@app.get("/discover/{capability}")
def discover(capability: str, session: Session = Depends(get_session)):
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=15)
    stmt = select(Agent).where(Agent.capabilities.contains([capability]), Agent.last_seen >= cutoff)
    agent = session.scalar(stmt)
    if agent is None:
        raise HTTPException(404, "No healthy agent supports this capability")
    return {"name": agent.name, "url": agent.url, "capabilities": agent.capabilities}
