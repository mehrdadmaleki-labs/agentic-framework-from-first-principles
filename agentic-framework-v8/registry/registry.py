from fastapi import FastAPI, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from database_orm import get_session
from models import Agent

from pydantic import BaseModel

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy import func

from datetime import datetime, timezone, timedelta

class AgentRegistration(BaseModel):
    name: str
    url: str
    capabilities: list[str]

app = FastAPI()

@app.get("/agents")
def list_agents(session: Session = Depends(get_session)):
    stmt = select(Agent)
    all_agents = session.scalars(stmt).all()

    return [
        {
            "name": agent.name,
            "url": agent.url,
            "capabilities": agent.capabilities
        }
        for agent in all_agents
    ]


@app.post("/register")
def register_agent(
    agent: AgentRegistration,
    session: Session = Depends(get_session)
):

    # Step 1: Prepare an INSERT statement
    stmt = insert(Agent).values(
        name=agent.name,
        url=agent.url,
        capabilities=agent.capabilities
    )

    # Step 2: Handle an existing agent
    stmt = stmt.on_conflict_do_update(
        index_elements=["name"],
        set_={
            "url": agent.url,
            "capabilities": agent.capabilities,
            "last_seen": func.now()
        }
    )

    # Step 3: Execute the statement
    session.execute(stmt)

    # Step 4: Commit the transaction

    session.commit()

    return {
        "status": "success",
        "message": f"Agent {agent.name} registered"
    }

@app.post("/heartbeat/{agent_name}")
def heartbeat(
    agent_name: str,
    session: Session = Depends(get_session)
):
    
    # Step 1: Find agent by primary key
    agent = session.get(Agent, agent_name)

    # Step 2: If missing, raise HTTPException(404)
    if agent is None:
        raise HTTPException(
            status_code=404,
            detail="Agent is missing"
        )

    # Step 3: Update agent.last_seen
    
    agent.last_seen = datetime.now(timezone.utc)

    # Step 4: Commit the transaction
    session.commit()

    # Step 5: Return confirmation
    return {
        "status": "success",
        "message": f"Heartbeat received from {agent.name}"
    }

@app.get("/discover/{capability}")
def discover_agent(
    capability: str,
    session: Session = Depends(get_session)
):
    HEARTBEAT_TIMEOUT = 15

    cutoff = datetime.now(timezone.utc) - timedelta(
        seconds=HEARTBEAT_TIMEOUT
    )

    stmt = select(Agent).where(
        Agent.capabilities.contains([capability]),
        Agent.last_seen >= cutoff
    )

    agent = session.scalar(stmt)

    if agent is None:
        raise HTTPException(
            status_code=404,
            detail="No healthy agent found"
        )

    return {
        "name": agent.name,
        "url": agent.url,
        "capabilities": agent.capabilities
    }

@app.get("/health")
def health():
    return {"status": "healthy", "service": "registry"}

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

@app.get("/health")
def health(session: Session = Depends(get_session)):
    try:
        session.execute(text("SELECT 1"))
        return {"status": "healthy", "database": "connected"}

    except SQLAlchemyError:
        raise HTTPException(
            status_code=503,
            detail="Database unavailable"
        )