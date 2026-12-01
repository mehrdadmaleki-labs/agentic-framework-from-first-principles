import os

from dotenv import load_dotenv
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from models import Agent

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")
DATABASE_URL = DATABASE_URL.replace(
    "postgresql://",
    "postgresql+psycopg://",
    1
)

engine = create_engine(DATABASE_URL)

with Session(engine) as session:
    capability = "MULTIPLY"

    stmt = select(Agent).where(
        Agent.capabilities.contains([capability])
    )

    agent = session.scalar(stmt)

    if agent is not None:
        print(agent.name)
        print(agent.url)
        print(agent.capabilities)
    else:
        print("No matching agents found.")


def get_session():
    with Session(engine) as session:
        yield session
    