# V7 — Persistent Agent Registry with PostgreSQL

**From Python dictionaries to a PostgreSQL-backed service registry**

V7 extends the [V6 agent registry](../agentic-framework-v6/) by replacing an in-memory Python dictionary with **PostgreSQL**. Agent A still discovers a specialist by capability; Agents B and C still expose calculation and statistics HTTP endpoints. The difference is that the registry now stores registrations persistently, even when the FastAPI registry process restarts.

This README documents **V7 as implemented so far**: PostgreSQL in Docker, SQL fundamentals, direct queries with Psycopg 3, ORM queries with SQLAlchemy 2, and the registry endpoints `GET /agents`, `GET /discover/{capability}`, and `POST /register`. Heartbeats, upserts, and database migrations are planned—not implemented yet.

## 1. The problem and the architecture

In V6, the registry kept registrations in a process-local dictionary:

```python
agents = {}
agents[agent.name] = agent.model_dump()
```

This was fast and simple, but restarting the registry erased its data. V7 stores the same information as rows in the PostgreSQL `agents` table.

```mermaid
flowchart TB
    User["External client"] -->|"POST /task"| A["Agent A: Coordinator · :8000"]
    B["Agent B: Calculator · :8001"] -->|"POST /register"| R["Registry API: FastAPI · :8003"]
    C["Agent C: Statistics · :8002"] -->|"POST /register"| R
    A -->|"GET /discover/MULTIPLY"| R
    R -->|"Discovered agent URL"| A
    A -->|"POST /calculate"| B
    A -->|"POST /statistics, when appropriate"| C
    R <-->|"ORM queries / updates"| DB[("PostgreSQL: agent_registry · :5432")]
```

**Separation of responsibilities:** The registry stores and discovers agent metadata; it does not calculate results. Only the registry needs database access. Agents and the coordinator continue communicating using HTTP.

> **Current limitation:** `POST /register` returns **409 Conflict** when a name already exists. The V6 self-registering agents will encounter this if their registrations are already in PostgreSQL. V7's upsert implementation will fix this in the next stage.

## 2. Project files

```text
agentic-framework-v7/
├── agent_a.py         # HTTP coordinator (V6-style capability discovery)
├── agent_b.py         # Calculator HTTP service
├── agent_c.py         # Statistics HTTP service
├── registry.py        # FastAPI registry, now backed by SQLAlchemy
├── database.py        # Direct Psycopg/SQL learning exercise
├── database_orm.py    # SQLAlchemy engine + get_session() dependency
├── models.py          # Agent ORM mapping
├── tools.py           # Calculation operations
├── .env               # Local database connection string (not committed)
└── README.md
```

You may still be adapting the copied V6 service files. The focus of the current V7 milestone is the **registry and database layer**, not changing the calculator's business logic.

## 3. PostgreSQL from first principles

A relational database stores data in **tables**. A row is one record; a column is one attribute. A **primary key** identifies each row uniquely. SQL is the language used to create tables and query or change their data.

Our table has the following columns:

| Column | PostgreSQL type | Purpose |
|---|---|---|
| `name` | `VARCHAR(100)` | Primary key, e.g. `calculator` |
| `url` | `TEXT` | HTTP endpoint for that agent |
| `capabilities` | `JSONB` | JSON array such as `["ADD", "MULTIPLY"]` |
| `last_seen` | `TIMESTAMPTZ` | Registration/last-activity timestamp (heartbeats not implemented yet) |

**Why JSONB?** It lets PostgreSQL store and query JSON arrays. For this educational registry, capabilities fit conveniently in one column. A normalized `agent_capabilities` table could be preferable in a larger system.

### Run PostgreSQL in Docker

The project uses the official PostgreSQL 18 image:

```bash
docker run --name agent-registry-db \
  -e POSTGRES_USER=agentadmin \
  -e POSTGRES_PASSWORD=devpassword \
  -e POSTGRES_DB=agent_registry \
  -p 5432:5432 \
  -v agent_registry_data:/var/lib/postgresql \
  -d postgres:18
```

- **Image:** The packaged PostgreSQL software (`postgres:18`).
- **Container:** A running instance of that image (`agent-registry-db`).
- **Port mapping:** `5432:5432` exposes PostgreSQL to programs on your Mac.
- **Named volume:** `agent_registry_data` keeps database files beyond the container's lifetime.

If the container already exists, use `docker start agent-registry-db`, not `docker run` again. Confirm it is running:

```bash
docker ps
```

Open PostgreSQL's interactive SQL shell:

```bash
docker exec -it agent-registry-db psql -U agentadmin -d agent_registry
```

Inside `psql`, create the table once:

```sql
CREATE TABLE agents (
    name VARCHAR(100) PRIMARY KEY,
    url TEXT NOT NULL,
    capabilities JSONB NOT NULL,
    last_seen TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);
```

Useful `psql` commands: `\d agents` (inspect table), `\pset pager off` (disable pager), `\q` (exit). Use single quotes for SQL string values; double quotes denote identifiers.

### Insert and query sample records

```sql
INSERT INTO agents (name, url, capabilities)
VALUES
  ('calculator', 'http://127.0.0.1:8001/calculate',
   '["ADD", "SUBTRACT", "MULTIPLY", "DIVISION"]'::jsonb),
  ('statistics', 'http://127.0.0.1:8002/statistics',
   '["MEAN", "MAX"]'::jsonb);
```

Run the insert only if these primary keys are not already present; otherwise PostgreSQL raises a duplicate-key error.

```sql
SELECT * FROM agents;

SELECT name, url
FROM agents
WHERE capabilities ? 'MULTIPLY';
```

The PostgreSQL JSONB `?` operator tests whether the string is present as a top-level array element (or object key). Here it identifies the calculator agent.

## 4. How a Python object reaches PostgreSQL

The fundamental transformation is **Python objects ↔ SQL/database values**, with the driver handling the network protocol. HTTP JSON is a separate boundary between agents and the registry.

```mermaid
flowchart TB
    H["Agent B sends HTTP JSON registration"] --> F["FastAPI POST /register"]
    F --> P["Pydantic AgentRegistration · validated Python object"]
    P --> O["SQLAlchemy Agent ORM instance"]
    O --> S["SQLAlchemy Session · add + commit"]
    S --> Q["SQLAlchemy builds SQL INSERT + binds parameters"]
    Q --> D["Psycopg 3 · PostgreSQL wire protocol over TCP"]
    D --> DB[("PostgreSQL · agents table")]
    DB -->|"SELECT results"| D
    D -->|"Database values"| M["SQLAlchemy maps rows to Agent objects"]
    M -->|"name, url, capabilities"| X["FastAPI serializes response as JSON"]
```

These are **different layers**, not competing technologies:

| Layer | Job |
|---|---|
| HTTP / FastAPI | Receives `/register`, `/agents`, and `/discover/...` requests and sends JSON responses |
| Pydantic | Validates incoming registration fields and creates a typed Python model |
| SQLAlchemy ORM | Maps a Python `Agent` object to the `agents` table and builds SQL |
| SQLAlchemy Session | Tracks ORM objects and manages database transactions |
| Psycopg 3 | Database driver that communicates with PostgreSQL |
| PostgreSQL | Executes SQL, enforces constraints, and persists records |

**Example write path:** Incoming JSON `{"name":"calculator",...}` → Pydantic `AgentRegistration` → SQLAlchemy `Agent(...)` → `session.add(...)` → `session.commit()` → PostgreSQL row.

**Example read path:** `GET /discover/MULTIPLY` → SQLAlchemy `SELECT` → Psycopg fetches rows → ORM `Agent` object → Python dictionary → JSON response with the agent's URL.

## 5. Direct SQL with Psycopg (`database.py`)

### Python ↔ PostgreSQL: direct-driver communication

![Python application communicates through the Psycopg 3 database driver and the PostgreSQL wire protocol over TCP with a PostgreSQL server running in Docker on port 5432. Query results return as Python objects.](assets/python-psycopg-postgresql.png)

*Direct connection without SQLAlchemy:* Python sends SQL and parameters through **Psycopg 3**. The driver communicates with PostgreSQL using its wire protocol over TCP; returned rows are converted into Python values. This is the lower-level path used in our `database.py` exercise. The ORM path in the previous section adds SQLAlchemy above Psycopg.

Install packages in your shared project virtual environment:

```bash
pip install "psycopg[binary]" sqlalchemy python-dotenv
```

Create `agentic-framework-v7/.env`:

```dotenv
DATABASE_URL=postgresql://agentadmin:devpassword@127.0.0.1:5432/agent_registry
```

**Keep `.env` out of Git** with a root `.gitignore` entry. `devpassword` is for local learning only.

Psycopg connects directly and executes SQL:

```python
import os
import psycopg
from dotenv import load_dotenv

load_dotenv()
DATABASE_URL = os.getenv("DATABASE_URL")

with psycopg.connect(DATABASE_URL) as conn:
    with conn.cursor() as cursor:
        capability = "MULTIPLY"
        cursor.execute(
            """
            SELECT name, url
            FROM agents
            WHERE capabilities ? %s;
            """,
            (capability,)
        )
        print(cursor.fetchone())
```

Expected output:

```text
('calculator', 'http://127.0.0.1:8001/calculate')
```

- `connect()` opens a PostgreSQL connection.
- `cursor.execute()` sends a SQL statement; `%s` binds a **value** separately from the SQL text (do not interpolate user input into SQL).
- `fetchone()` retrieves the first result row as a tuple by default.
- The context managers clean up resources; a successful connection block commits its transaction, while an exception rolls it back.

## 6. SQLAlchemy ORM (`models.py` and `database_orm.py`)

An **ORM** (object-relational mapper) connects Python classes to relational tables. It does *not* replace PostgreSQL or Psycopg: SQLAlchemy still generates SQL and uses the driver to send it.

### `models.py`: Map the existing table

```python
from datetime import datetime
from sqlalchemy import String, Text, DateTime, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

class Base(DeclarativeBase):
    pass

class Agent(Base):
    __tablename__ = "agents"

    name: Mapped[str] = mapped_column(String(100), primary_key=True)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    capabilities: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    last_seen: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.current_timestamp()
    )
```

This class describes the **already-created** table. `Mapped[...]` describes the Python-facing attribute type; `mapped_column(...)` specifies database column information.

### `database_orm.py`: Engine and sessions

```python
import os
from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

load_dotenv()
DATABASE_URL = os.environ["DATABASE_URL"].replace(
    "postgresql://", "postgresql+psycopg://", 1
)

engine = create_engine(DATABASE_URL)

def get_session():
    with Session(engine) as session:
        yield session
```

- **Engine:** Configures connections and connection pooling.
- **Session:** Provides a unit of ORM work and transaction management.
- **`yield` dependency:** Allows FastAPI to provide and clean up one session per request.

Keep standalone experiment queries out of this module's import-time execution. They belong in a separate script or under `if __name__ == "__main__":`.

### Compare query styles

```python
# Psycopg: write SQL and fetch a tuple
cursor.execute("SELECT name, url FROM agents WHERE capabilities ? %s", ("MULTIPLY",))
row = cursor.fetchone()

# SQLAlchemy: query mapped objects
from sqlalchemy import select
from models import Agent

stmt = select(Agent).where(Agent.capabilities.contains(["MULTIPLY"]))
agent = session.scalar(stmt)  # Returns one Agent or None
# agent.name, agent.url, agent.capabilities
```

`session.scalar(stmt)` returns the first scalar result directly. Alternatively, `session.scalars(stmt).first()` works; do **not** call `.first()` on `session.scalar(stmt)`.

## 7. Persistent FastAPI registry (`registry.py`)

The registry preserves the V6 endpoints but now uses SQLAlchemy sessions instead of `agents = {}`.

```python
from fastapi import FastAPI, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session
from database_orm import get_session
from models import Agent

app = FastAPI()

class AgentRegistration(BaseModel):
    name: str
    url: str
    capabilities: list[str]

@app.get("/agents")
def list_agents(session: Session = Depends(get_session)):
    all_agents = session.scalars(select(Agent)).all()
    return [
        {"name": a.name, "url": a.url, "capabilities": a.capabilities}
        for a in all_agents
    ]

@app.get("/discover/{capability}")
def discover_agent(capability: str, session: Session = Depends(get_session)):
    stmt = select(Agent).where(Agent.capabilities.contains([capability]))
    agent = session.scalar(stmt)
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    return {
        "name": agent.name,
        "url": agent.url,
        "capabilities": agent.capabilities,
    }

@app.post("/register")
def register_agent(
    agent: AgentRegistration,
    session: Session = Depends(get_session),
):
    existing = session.get(Agent, agent.name)
    if existing is not None:
        raise HTTPException(status_code=409, detail="Agent already registered")

    new_agent = Agent(
        name=agent.name,
        url=agent.url,
        capabilities=agent.capabilities,
    )
    session.add(new_agent)
    session.commit()
    return {"status": "success", "message": f"Agent {agent.name} registered"}
```

These are regular `def` endpoints because the ORM is using synchronous database calls. FastAPI runs synchronous path handlers in a thread pool.

### Understanding the write transaction

```mermaid
sequenceDiagram
    participant Client as Agent / curl
    participant API as FastAPI Registry
    participant Session as SQLAlchemy Session
    participant DB as PostgreSQL
    Client->>API: POST /register
    API->>Session: session.get(Agent, name)
    Session->>DB: SELECT by primary key
    DB-->>Session: Existing row or none
    alt Agent already exists
        API-->>Client: HTTP 409 Conflict
    else New agent
        API->>Session: add(Agent(...))
        API->>Session: commit()
        Session->>DB: INSERT + COMMIT
        DB-->>Session: Confirm committed
        API-->>Client: HTTP 200 success
    end
```

`session.add()` marks an ORM object for insertion. `session.commit()` flushes pending changes and commits the transaction. Checking `session.get()` first is useful for learning, but **a unique-key race is still possible** when two registrations arrive simultaneously; later we'll handle it with a PostgreSQL upsert or database integrity-error handling.

## 8. Run and test the registry

From the V7 folder, with the virtual environment active and PostgreSQL running:

```bash
uvicorn registry:app --port 8003 --reload
```

**List all stored registrations:**

```bash
curl http://127.0.0.1:8003/agents
```

**Find a specialist by capability:**

```bash
curl http://127.0.0.1:8003/discover/MULTIPLY
curl http://127.0.0.1:8003/discover/MEAN
```

**Missing capability → 404:**

```bash
curl -i http://127.0.0.1:8003/discover/POWER
```

**Register a new test agent:**

```bash
curl -i -X POST http://127.0.0.1:8003/register \
  -H "Content-Type: application/json" \
  -d '{"name":"test_agent","url":"http://127.0.0.1:8004/test","capabilities":["TEST"]}'
```

**Register an existing agent → 409:**

```bash
curl -i -X POST http://127.0.0.1:8003/register \
  -H "Content-Type: application/json" \
  -d '{"name":"calculator","url":"http://127.0.0.1:8001/calculate","capabilities":["ADD","MULTIPLY"]}'
```

Expected: `HTTP/1.1 409 Conflict` and `{"detail":"Agent already registered"}`.

**Persistence test:** Stop and restart only the FastAPI registry, then call `/agents` again. The same records should remain in PostgreSQL. A database-backed registry persists metadata; it does **not** prove the registered services are running.

## 9. Important limitations and next steps

**Implemented so far:** Persistent table, PostgreSQL connection, Psycopg queries, ORM models, session-per-request dependency, registration, listing, discovery, and explicit 404/409 errors.

**Not implemented yet:**

1. **Upserts:** Re-registering the same agent should update its URL/capabilities instead of returning 409.
2. **Heartbeat and health filtering:** Add `POST /heartbeat/{agent_name}`, update `last_seen`, and exclude stale agents from discovery.
3. **Deregistration:** Remove or deactivate entries when an agent shuts down.
4. **Database migrations:** Manage schema changes safely (for example with Alembic).
5. **Production resilience:** Database exception handling, authenticated registration, pool configuration, and environment-specific configuration.

**Next milestone: V7.5 — PostgreSQL upserts and transactions.** We'll use PostgreSQL's `INSERT ... ON CONFLICT DO UPDATE` through SQLAlchemy to make automatic self-registration work cleanly after agent restarts.
