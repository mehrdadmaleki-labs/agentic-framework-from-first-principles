# V8 — Containerised Agent Framework, from First Principles

**Milestone:** run five independent services with a single Docker Compose project: **Agent A** (coordinator), **Agent B** (calculator), **Agent C** (statistics), **registry** (discovery and heartbeats), and **PostgreSQL** (persistent agent metadata).

This version uses deterministic services, **not LLM-powered autonomous agents**. The goal is to understand **how distributed programs are packaged, addressed, started, monitored and recovered** before introducing message brokers in V9.

## 1. Why V8 exists: evolution from V7

In V7, each Python process ran separately on the host. The registry stored registrations in PostgreSQL, and Agents B/C sent periodic heartbeats. We had to start and manage the processes ourselves; addresses such as `127.0.0.1:8003` assumed everything ran on the same host.

V8 does **not** replace the application logic. It changes **how applications are packaged and connected**.

| Stage | Question or problem | V8 solution |
|---|---|---|
| **V8.1** | How can Python and its dependencies run independently of my Mac's `.venv`? | Dockerfile → image → container |
| **V8.2** | How do PostgreSQL and the registry start together and communicate? | Compose services, network, `DATABASE_URL`, persistent volume |
| **V8.3** | How do Agents B/C find the registry without using host loopback? | Compose DNS names (`registry`, `agent-b`, `agent-c`) |
| **V8.4** | Can a client call one API without knowing which worker performs the operation? | Agent A discovers an agent and forwards the request |
| **V8.5** | Does a running container mean its API is usable? | HTTP `/health` and Docker health checks |
| **V8.6** | How can dependent services start in the right order and recover from failures? | `service_healthy`, heartbeat expiry, restarts and recovery tests |

## 2. Final system: five processes, five containers

```mermaid
flowchart TB
    Client["Client on Mac<br/>127.0.0.1:8000"]
    subgraph Net["Docker Compose private network"]
        A["Agent A: Coordinator<br/>agent-a:8000"]
        R["Registry: FastAPI<br/>registry:8003"]
        DB[("PostgreSQL<br/>db:5432")]
        B["Agent B: Calculator<br/>agent-b:8001"]
        C["Agent C: Statistics<br/>agent-c:8002"]

        A -->|"1. GET /discover/op"| R
        R -->|"2. SELECT healthy agent"| DB
        DB -.->|"3. Matching agent record"| R
        R -.->|"4. Return agent URL"| A

        A -->|"5a. POST /calculate"| B
        B -.->|"6a. JSON result"| A
        A -->|"5b. POST /statistics"| C
        C -.->|"6b. JSON result"| A

        B -->|"Register + heartbeat every 5s"| R
        C -->|"Register + heartbeat every 5s"| R
        R -->|"INSERT / UPDATE last_seen"| DB
    end
    Client -->|"POST /task"| A
    A -.->|"Final JSON response"| Client
```

**Diagram key:** Solid arrows indicate requests or writes; dashed arrows indicate responses. Paths 5a/6a and 5b/6b are alternatives selected by the operation, not two mandatory calls.

**Responsibilities:** Agent A routes; Agents B/C calculate; the registry locates agents with recent heartbeats; PostgreSQL persists registration metadata. The registry does **not** perform calculations.

## 3. Docker from first principles

### 3.1 Image, container and Dockerfile

A **Dockerfile** is a recipe for building a filesystem and runtime configuration. An **image** is a read-only, layered package containing an application and its dependencies. A **container** is an isolated running instance of the image, with its own process and network namespace; it shares the host's kernel (on macOS, containers run within Docker Desktop's Linux VM).

```mermaid
flowchart LR
    S["Python source + requirements.txt"] --> D["Dockerfile"]
    D -->|"docker build"| I["Image: agent-registry:v8"]
    I -->|"docker run / compose up"| C["Running container"]
```

A minimal `registry/Dockerfile`:

```dockerfile
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 8003
CMD ["uvicorn", "registry:app", "--host", "0.0.0.0", "--port", "8003"]
```

- `FROM` picks the base image. `WORKDIR /app` sets the current directory **inside** the image.
- `COPY requirements.txt .` copies from the build context into `/app`.
- `COPY . .` has **two arguments**: the first `.` is the **source** (entire build context, e.g. `./registry`); the second `.` is the **destination** (`/app`, because of `WORKDIR`).
- `RUN` installs dependencies **during build**. Your Mac's virtual environment is not automatically included.
- `EXPOSE 8003` documents the container's listening port; it does **not** publish the port to your Mac.
- `CMD` runs Uvicorn when the container starts. `registry:app` means *import module `registry` and read its variable `app`*.
- `--host 0.0.0.0` makes Uvicorn listen on all container network interfaces; `127.0.0.1` alone would only accept connections from inside that container.

Build and test an image:

```bash
docker build -t agent-registry:v8 ./registry
docker run --rm agent-registry:v8 \
  python -c "import fastapi, sqlalchemy, psycopg; print('Dependencies OK')"
```

`-t` means **tag** (`name:tag`); `./registry` is the **build context**, not an image name. `--rm` removes the test container after it exits. `--no-cache` in `docker build --no-cache ...` forces build instructions to execute rather than reusing cached layers.

### 3.2 Why does Docker show `sha256:...`?

Docker assigns an image ID based on a **SHA-256 cryptographic digest of its image configuration JSON**; image layers and manifest objects also use content digests. The tag `agent-registry:v8` is a **human-readable, mutable pointer** to an image. The digest is **content-derived**: changing hashed bytes changes the digest with overwhelming probability.

```text
Human reference:  agent-registry:v8
Image ID:         sha256:ab12cd34...  (digest of image config)
```

**Why use hashing?** Content identification and integrity checks. SHA-256 is a one-way cryptographic hash, **not encryption**, and the tag alone does not guarantee reproducible builds. Be careful to distinguish an **image ID** (config digest) from a **repository digest** (usually a manifest digest).

## 4. Docker networking: where does `127.0.0.1` point?

`127.0.0.1` means **this network namespace**. From your Mac, it means your Mac; from Agent B's container, it means **Agent B's container**, not the registry. Compose creates a private network with built-in service-name DNS.

| Origin → destination | Address used | Why |
|---|---|---|
| Mac → Agent A | `http://127.0.0.1:8000` | Compose publishes host port 8000 |
| Mac → Agent B | `http://127.0.0.1:8001` | Host port 8001 → container 8001 |
| Agent A → registry | `http://registry:8003` | Internal DNS resolves `registry` |
| Agent A → Agent B | `http://agent-b:8001/calculate` | Registry returns a service-network URL |
| Agent B/C → registry | `http://registry:8003` | Container-to-container HTTP |
| Registry → database | `db:5432` | Internal DNS plus TCP/PostgreSQL protocol |

```mermaid
flowchart LR
    Mac["Mac: curl 127.0.0.1:8000"] -->|"published port 8000:8000"| A["Agent A container"]
    A -->|"registry:8003"| R["Registry container"]
    R -->|"db:5432"| DB[("PostgreSQL container")]
```

Compose `ports: ["8000:8000"]` is **host port : container port**. Internal services typically do not need published ports; we expose B/C and the registry here for learning and manual tests. `EXPOSE` and `ports` are not the same mechanism.

## 5. Repository layout and configuration

```text
agentic-framework-v8/
├── compose.yaml
├── agent_a/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── agent_a.py
├── agent_b/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── agent_b.py
├── agent_c/
│   ├── Dockerfile
│   ├── requirements.txt
│   └── agent_c.py
└── registry/
    ├── Dockerfile
    ├── requirements.txt
    ├── registry.py
    ├── database_orm.py
    └── models.py
```

The **V7 Python logic was copied forward**. In V8, agent registration URLs changed to Docker hostnames; the registry's database URL changed to `db:5432`. For an educational local setup, a compact example Compose configuration is:

```yaml
services:
  db:
    image: postgres:18
    environment:
      POSTGRES_USER: agentadmin
      POSTGRES_PASSWORD: devpassword  # local demo only
      POSTGRES_DB: agent_registry
    volumes:
      - postgres_data:/var/lib/postgresql
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U agentadmin -d agent_registry"]
      interval: 5s
      timeout: 3s
      retries: 5

  registry:
    build: ./registry
    ports: ["8003:8003"]
    environment:
      DATABASE_URL: postgresql+psycopg://agentadmin:devpassword@db:5432/agent_registry
    depends_on:
      db:
        condition: service_healthy
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8003/health', timeout=2)"]
      interval: 5s
      timeout: 3s
      retries: 3
      start_period: 10s

  agent-b:
    build: ./agent_b
    ports: ["8001:8001"]
    restart: unless-stopped
    depends_on:
      registry:
        condition: service_healthy
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/health', timeout=2)"]
      interval: 5s
      timeout: 3s
      retries: 3
      start_period: 10s

  agent-c:
    build: ./agent_c
    ports: ["8002:8002"]
    restart: unless-stopped
    depends_on:
      registry:
        condition: service_healthy
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8002/health', timeout=2)"]
      interval: 5s
      timeout: 3s
      retries: 3
      start_period: 10s

  agent-a:
    build: ./agent_a
    ports: ["8000:8000"]
    depends_on:
      registry:
        condition: service_healthy
      agent-b:
        condition: service_healthy
      agent-c:
        condition: service_healthy

volumes:
  postgres_data:
```

The health endpoints `/health` must exist in the relevant Python services; the registry version should run `SELECT 1` against PostgreSQL. `DATABASE_URL` is an **environment variable supplied by Compose**, so a `.env` file is optional. `os.getenv("DATABASE_URL")` reads the process environment—it does not itself open a `.env` file.

**Security boundary:** The password here is intentionally a *local-development example*. Use secrets or managed credentials outside a learning environment; do not commit real passwords.

## 6. PostgreSQL and the registry: how a Python object becomes a row

The database table created in V8 is:

```sql
CREATE TABLE agents (
    name VARCHAR(100) PRIMARY KEY,
    url TEXT NOT NULL,
    capabilities JSONB NOT NULL,
    last_seen TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
);
```

A FastAPI request arrives as HTTP **bytes**. The JSON is decoded into a Python value and validated by **Pydantic**. A SQLAlchemy model represents a row as a Python object. **SQLAlchemy** builds SQL; **Psycopg** drives the PostgreSQL connection and converts values; PostgreSQL stores the data.

```mermaid
flowchart TD
    A["HTTP request body: JSON bytes"] --> B["FastAPI parses JSON"]
    B --> C["Pydantic AgentRegistration object"]
    C --> D["SQLAlchemy INSERT / upsert"]
    D --> E["Psycopg driver"]
    E -->|"PostgreSQL protocol over TCP"| DB[("PostgreSQL agents table")]
    DB -->|"Rows / confirmation"| E
    E --> D
    D --> F["Python response object → JSON HTTP response"]
```

The registry exposes:

| Method / path | Effect |
|---|---|
| `POST /register` | Insert a new registration or update existing one (PostgreSQL upsert) |
| `GET /agents` | List all persisted registrations, including stale ones |
| `POST /heartbeat/{agent_name}` | Refresh that agent's `last_seen` timestamp |
| `GET /discover/{capability}` | Return an agent with that capability and a recent heartbeat, or 404 |
| `GET /health` | Check that the registry responds **and** PostgreSQL can execute `SELECT 1` |

An **upsert** uses `INSERT ... ON CONFLICT (name) DO UPDATE`. This prevents duplicate-primary-key failures on agent restarts. A `session.commit()` persists the change; the session represents a unit of database work, not the database itself.

## 7. Heartbeats, discovery and health checks are different

Agent B/C register on startup and run an `asyncio` loop that calls the registry every **5 seconds**. The registry stores `last_seen`; discovery accepts only records with timestamps in the last **15 seconds**.

```python
# Conceptual SQLAlchemy discovery predicate:
cutoff = datetime.now(timezone.utc) - timedelta(seconds=15)
stmt = select(Agent).where(
    Agent.capabilities.contains([capability]),
    Agent.last_seen >= cutoff
)
```

A heartbeat tells us the registry **recently heard from the agent**; it does not prove that the calculation endpoint is functioning. Docker's HTTP `/health` check probes the service separately. `depends_on: condition: service_healthy` gates **startup** on that check. `restart: unless-stopped` restarts a container whose main process exits; Docker does **not** restart it simply because its health status becomes `unhealthy`.

```mermaid
flowchart LR
    DB["PostgreSQL ready"] --> R["Registry ready"]
    R --> B["Agent B ready"]
    R --> C["Agent C ready"]
    B --> A["Agent A starts"]
    C --> A
```

In Agent B/C, `asyncio.create_task(heartbeat_loop(client))` runs the periodic loop concurrently; `await asyncio.sleep(5)` yields control to other tasks. FastAPI's `lifespan` starts registration and heartbeats **before `yield`**, runs the server **during `yield`**, and cancels the heartbeat task **after `yield`** during shutdown.

## 8. Inspect the complete request flow (end to end)

Example: the client requests `3 + 5`. **Agent A never computes 3 + 5**; it only discovers and forwards.

```mermaid
sequenceDiagram
    participant U as Client (Mac)
    participant A as Agent A
    participant R as Registry
    participant DB as PostgreSQL
    participant B as Agent B
    U->>A: POST /task {x:3, y:5, op:ADD}
    A->>R: GET /discover/ADD
    R->>DB: SELECT matching agent with recent last_seen
    DB-->>R: calculator + http://agent-b:8001/calculate
    R-->>A: Agent B URL + capabilities
    A->>B: POST /calculate {x:3, y:5, op:ADD}
    B-->>A: {result:8.0}
    A-->>U: {result:8.0}
```

**Read the arrows in order:** (1) Mac sends HTTP to the published Agent A port; (2) Agent A asks the registry for `ADD`; (3) registry queries PostgreSQL; (4) registry returns Agent B's **internal Docker URL**; (5) Agent A posts the original JSON to Agent B; (6) the result returns through Agent A to the client. A `MEAN` request follows the same path but routes to Agent C's `/statistics`.

### Working test commands

```bash
docker compose config -q
docker compose up -d --build
docker compose ps

# Calculator: 3 + 5 = 8
curl -X POST http://127.0.0.1:8000/task \
  -H 'Content-Type: application/json' \
  -d '{"x":3,"y":5,"op":"ADD"}'

# Calculator: 3 / 5 = 0.6
curl -X POST http://127.0.0.1:8000/task \
  -H 'Content-Type: application/json' \
  -d '{"x":3,"y":5,"op":"DIVISION"}'

# Statistics: (3 + 5) / 2 = 4
curl -X POST http://127.0.0.1:8000/task \
  -H 'Content-Type: application/json' \
  -d '{"x":3,"y":5,"op":"MEAN"}'
```

The calculator's final registered capability strings are **`ADD`, `MULTIPLY`, `DIVISION`, `SUBTRACT`** (not `SUBTRACTION`); statistics supports **`MEAN`, `MAX`**. Operation names must match the request, registration, and handler **exactly**.

To observe internal behaviour:

```bash
docker compose logs -f agent-a registry agent-b agent-c
curl http://127.0.0.1:8003/agents
curl -i http://127.0.0.1:8003/discover/DIVISION
```

## 9. Inspect failure and recovery (the heartbeat experiment)

Stop Agent C, allow its 15-second heartbeat window to expire, then try `MEAN`. The registry can still **list** the stale agent via `/agents` but should **not discover** it via `/discover/MEAN`.

```mermaid
sequenceDiagram
    participant U as Client
    participant A as Agent A
    participant R as Registry
    participant C as Agent C
    U->>A: POST /task MEAN
    A->>R: GET /discover/MEAN
    R-->>A: Agent C URL
    A->>C: POST /statistics
    C-->>A: mean = 4
    A-->>U: mean = 4
    Note over C: Agent C stops
    Note over R: Heartbeat expires (15 s)
    U->>A: POST /task MEAN
    A->>R: GET /discover/MEAN
    R-->>A: HTTP 404
    A-->>U: HTTP 404
    Note over C: Agent C restarts and registers
    U->>A: POST /task MEAN
    A->>R: GET /discover/MEAN
    R-->>A: Agent C URL
    A->>C: POST /statistics
    C-->>A: mean = 4
    A-->>U: mean = 4
```

Reproduce it:

```bash
# Healthy: response should contain {"mean":4.0}
curl -X POST http://127.0.0.1:8000/task -H 'Content-Type: application/json' \
  -d '{"x":3,"y":5,"op":"MEAN"}'

docker compose stop agent-c
sleep 16
# Stale: Agent A should return HTTP 404
curl -i -X POST http://127.0.0.1:8000/task -H 'Content-Type: application/json' \
  -d '{"x":3,"y":5,"op":"MEAN"}'

docker compose start agent-c
# After registration succeeds, repeat the curl: HTTP 200 / mean 4.0
```

**What this demonstrates:** registry metadata survives an agent's shutdown; liveness is inferred from recent heartbeats; restart registration performs an **upsert**, refreshing the row. This is **failure detection**, not a guarantee of uninterrupted service. A temporary outage or missed heartbeat can make a live service appear stale.

## 10. Debugging by system boundary: what we actually encountered

| Symptom | Layer | Explanation / fix |
|---|---|---|
| `ModuleNotFoundError: fastapi` during `docker run` | **Image/dependencies** | The image was built without FastAPI; check `requirements.txt`, `COPY`, `RUN pip install`, and rebuild |
| `Attribute "app" not found in module "registry"` | **Python/Uvicorn** | `registry.py` was empty; copy the V7 registry code containing `app = FastAPI()` |
| `curl: (7) Couldn't connect to server` on `:8003` | **Container process/port** | Registry container had exited; inspect `docker compose ps -a` and logs |
| `{"detail":"Not Found"}` from `/calculate` | **FastAPI routing** | Agent B had registration/heartbeats but no `@app.post("/calculate")` |
| `No healthy agent supports DIVISION` | **Registry metadata** | Calculation implementation changed but registration still omitted `DIVISION`; update advertised capabilities and restart B |
| `Upstream service returned an error` | **Agent A error mapping** | Agent A discovered B, but B returned an error; call B directly and inspect its logs |
| Direct `/calculate` returned HTTP 500 | **Agent B business logic** | An unhandled Python exception occurred; inspect traceback with `docker compose logs agent-b` |
| `services.volumes.postgres_data ... schema` | **Compose YAML** | Top-level `volumes:` was indented beneath `services:`; correct hierarchy, validate with `docker compose config -q` |

**Useful inspection commands:**

```bash
docker compose ps -a                   # including exited containers
docker compose logs --tail=60 agent-b # server-side Python traceback
docker compose exec db psql -U agentadmin -d agent_registry
# In psql: SELECT name, capabilities, last_seen FROM agents;
docker compose down                    # stop/remove containers and network
# Do NOT use 'docker compose down -v' unless you intend to delete DB volumes.
```

A **502** from Agent A can conceal a **500** from Agent B because Agent A maps upstream HTTP errors to a generic response. Debug from **outermost to innermost**: client → coordinator → discovery → worker → database. Docker health status and successful registry discovery do **not** mean every worker operation is correct.

## 11. What V8 does—and does not—solve

**Achieved:** independently packaged services, reproducible build instructions, Compose-managed internal networking, PostgreSQL persistence, capability-based routing, heartbeat-based discovery, readiness gating, HTTP health checks, and an observable stop/restart experiment.

**Not production-ready yet:** registration at startup can fail if the registry becomes unavailable; HTTP timeouts/retries are basic; heartbeat timeout may yield false negatives; no agent authentication; no durable task queue; no automatic recovery on `unhealthy` status alone; no migrations or multi-replica orchestration. Future work can introduce queue-based execution and stronger failure semantics.

**Next milestone: V9 — Reliable Messaging.** Move beyond request/response HTTP by introducing a message broker, task identifiers, acknowledgements, retries and recovery from worker failure—again, from first principles.
