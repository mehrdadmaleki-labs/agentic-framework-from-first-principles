from fastapi import FastAPI, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from database_orm import get_session
from models import Agent

from pydantic import BaseModel

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy import func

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

@app.get("/discover/{capability}")
def discover_agent(
    capability: str,
    session: Session = Depends(get_session)
):

    # Step 1: Build SQLAlchemy query
    stmt = select(Agent).where(
        Agent.capabilities.contains([capability])
    )

    # Step 2: Retrieve the first matching agent
    agent = session.scalar(stmt)

    # Step 3: If agent is None, raise HTTPException(404)
    if agent is None:
        raise HTTPException(
            status_code=404, 
            detail="agent not found"
            )
   
    return {
        "name":agent.name,
        "url": agent.url,
        "capabilities":agent.capabilities
    }

    # Step 4: Return name, URL, and capabilities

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