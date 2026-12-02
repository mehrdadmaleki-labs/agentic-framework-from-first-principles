# V7 — Persistent, Health-Aware Agent Registry

**Evolution:** in-memory discovery → PostgreSQL persistence → atomic registration → heartbeat-based discovery.

V7 keeps the V6 services: **Agent A** coordinates requests (`:8000`), **Agent B** calculates `ADD`/`MULTIPLY` (`:8001`), **Agent C** provides `MEAN`/`MAX` (`:8002`), and the **registry** handles discovery (`:8003`). Only the registry talks to PostgreSQL (`:5432`).

## 1. Why V7? The idea, step by step

| Stage | Problem | Solution |
|---|---|---|
| **V6** | Restarting the registry erased `agents = {}` | Replace the dictionary with PostgreSQL |
| **V7.1–2** | How does Python talk to a database? | Dockerized PostgreSQL; SQL via Psycopg 3 |
| **V7.3** | Hand-written SQL everywhere is repetitive | SQLAlchemy ORM, model, engine, session |
| **V7.4** | Registration/discovery must survive restarts | FastAPI registry using database queries |
| **V7.5** | Re-registering an existing agent returned `409` | PostgreSQL atomic **upsert** |
| **V7.6** | The database cannot tell whether an agent stopped | `POST /heartbeat/{agent_name}` updates `last_seen` |
| **V7.7** | Stale agents still appeared in discovery | Filter out heartbeats older than 15 seconds |
| **V7.8** | Manual `curl` heartbeats are impractical | Agent B/C send heartbeats automatically via `asyncio` and FastAPI `lifespan` |

## 2. Final architecture

```mermaid
flowchart TB
    Client["Client"] -->|"POST /task"| A["Agent A: Coordinator :8000"]
    A -->|"GET /discover/{capability}"| R["Registry: FastAPI :8003"]
    R -->|"Return active agent URL"| A
    A -->|"POST /calculate"| B["Agent B: Calculator :8001"]
    A -->|"POST /statistics"| C["Agent C: Statistics :8002"]
    B -->|"Register + heartbeat every 5 s"| R
    C -->|"Register + heartbeat every 5 s"| R
    R <-->|"SQLAlchemy / Psycopg"| DB[("PostgreSQL: agents table :5432")]
```

**Key separation:** agents do the work, the registry stores metadata, and Agent A chooses an endpoint. Heartbeats indicate *recent contact*, not guaranteed application health.

## 3. PostgreSQL: from Python objects to rows

Create a PostgreSQL 18 container (if missing):

```bash
docker run --name agent-registry-db \
  -e POSTGRES_USER=agentadmin \
  -e POSTGRES_PASSWORD=devpassword \
  -e POSTGRES_DB=agent_registry \
  -p 5432:5432 \
  -v agent_registry_data:/var/lib/postgresql \
  -d postgres:18
```

For an existing container, run `docker start agent-registry-db`. **Keep the named volume** `agent_registry_data`: it preserves database files if the container is removed. Connect with:

```bash
docker exec -it agent-registry-db psql -U agentadmin -d agent_registry
```

Our table (create once, if absent):

```sql
CREATE TABLE agents (
    name VARCHAR(100) PRIMARY KEY,
    url TEXT NOT NULL,
    capabilities JSONB NOT NULL,
    last_seen TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);
```

- **Primary key (`name`)** prevents duplicate agent names.
- **`JSONB`** stores queryable arrays like `["ADD", "MULTIPLY"]`.
- **`TIMESTAMPTZ`** stores the last registration/heartbeat time.

### Path A — Direct SQL with Psycopg

![Python to PostgreSQL using Psycopg](assets/python-psycopg-postgresql.png)

```python
with psycopg.connect(DATABASE_URL) as conn:
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT name, url FROM agents WHERE capabilities ? %s",
            ("MULTIPLY",)
        )
        print(cursor.fetchone())  # Python tuple
```

Python sends SQL + parameters through **Psycopg → TCP/PostgreSQL protocol → PostgreSQL**; results are decoded back into Python values. Use parameter binding (`%s`) instead of interpolating untrusted strings into SQL.

### Path B — SQLAlchemy ORM (used by the registry)

```mermaid
flowchart LR
    J["HTTP JSON"] --> P["Pydantic AgentRegistration"]
    P --> O["SQLAlchemy Agent / statement"]
    O --> S["Session + Engine"]
    S --> D["Psycopg 3 driver"]
    D <-->|"TCP / SQL"| PG[("PostgreSQL")]
```

The `Agent` ORM class in `models.py` maps Python attributes (`name`, `url`, `capabilities`, `last_seen`) to the `agents` table. `database_orm.py` creates the **engine**, while `get_session()` supplies a short-lived **Session** per request:

```python
def get_session():
    with Session(engine) as session:
        yield session
```

For example, SQLAlchemy turns this into a SQL query against JSONB:

```python
stmt = select(Agent).where(Agent.capabilities.contains(["MULTIPLY"]))
agent = session.scalar(stmt)
```

## 4. How the registry evolved

### V7.4 — Persistent registration and discovery

- `GET /agents` → `session.scalars(select(Agent)).all()` lists all registrations.
- `GET /discover/{capability}` → finds a matching agent.
- `POST /register` → saves agent metadata to the database.

Initially, registering the same name twice triggered **HTTP 409**.

### V7.5 — Atomic upsert

Instead of querying first and then inserting, PostgreSQL handles conflicts in one statement:

```python
stmt = insert(Agent).values(
    name=agent.name, url=agent.url, capabilities=agent.capabilities
)
stmt = stmt.on_conflict_do_update(
    index_elements=["name"],
    set_={
        "url": agent.url,
        "capabilities": agent.capabilities,
        "last_seen": func.now()
    }
)
session.execute(stmt)
session.commit()
```

**Insert if new; update if present.** `commit()` makes the transaction durable. Repeated startup registration is now safe from duplicate-key failures.

### V7.6–7 — Heartbeats and health-aware discovery

`POST /heartbeat/{agent_name}` gets the row by primary key, updates `agent.last_seen = datetime.now(timezone.utc)`, then commits. Unknown names return **404**.

Discovery now checks **both capability and freshness**:

```python
cutoff = datetime.now(timezone.utc) - timedelta(seconds=15)
stmt = select(Agent).where(
    Agent.capabilities.contains([capability]),
    Agent.last_seen >= cutoff
)
agent = session.scalar(stmt)
if agent is None:
    raise HTTPException(404, "No healthy agent found")
```

An old row remains in `/agents`, but disappears from `/discover/{capability}`. Keep **only one** `/discover/{capability}` route in `registry.py`; an earlier duplicate route can shadow the health-aware one.

### V7.8 — Automatic heartbeats

In **each** specialist agent's FastAPI `lifespan`:

1. `POST /register` at startup (the upsert refreshes `last_seen`).
2. Start a background coroutine with `asyncio.create_task(...)`.
3. Send `POST /heartbeat/{name}` every **5 seconds**, using `httpx.AsyncClient` and `await asyncio.sleep(5)`.
4. On shutdown, call `task.cancel()` and await it, handling `asyncio.CancelledError`.

```mermaid
sequenceDiagram
    participant B as Agent B (or C)
    participant R as Registry
    participant DB as PostgreSQL
    B->>R: POST /register
    R->>DB: INSERT ... ON CONFLICT DO UPDATE
    loop Every 5 seconds
        B->>R: POST /heartbeat/{name}
        R->>DB: UPDATE last_seen
    end
    Note over B: Agent stops
    Note over R: After >15 seconds without heartbeat, discovery excludes it
```

**Configuration:** Agent B: `name=calculator`, URL `http://127.0.0.1:8001/calculate`, capabilities `ADD`, `MULTIPLY`. Agent C: `name=statistics`, URL `http://127.0.0.1:8002/statistics`, capabilities `MEAN`, `MAX`. **Both use registry URL `http://127.0.0.1:8003`** when running locally outside containers.

## 5. Run and verify V7

With the project environment and dependencies installed, start each in its own terminal:

```bash
# Terminal 1: database
docker start agent-registry-db
# Terminal 2: registry
uvicorn registry:app --port 8003
# Terminal 3: calculator
uvicorn agent_b:app --port 8001
# Terminal 4: statistics
uvicorn agent_c:app --port 8002
```

Use these commands in a fifth terminal:

```bash
curl -i http://127.0.0.1:8003/agents
curl -i http://127.0.0.1:8003/discover/MULTIPLY  # 200 while B heartbeats
sleep 20
curl -i http://127.0.0.1:8003/discover/MULTIPLY  # still 200
```

Then **stop Agent B**, wait at least 16 seconds after its final heartbeat, and query again: discovery should return **404**. Restart B: its upsert and heartbeats should make discovery return **200** again. Verify timestamps in `psql`:

```sql
SELECT name, last_seen, CURRENT_TIMESTAMP - last_seen AS elapsed FROM agents;
```

> **Scope:** This demonstrates time-based availability. It does not yet include retrying failed startup registration, authenticated agents, schema migrations, multiple instances per capability, or Docker Compose service networking. **V8** will containerize all five services and replace localhost-based service URLs with Docker service names.
