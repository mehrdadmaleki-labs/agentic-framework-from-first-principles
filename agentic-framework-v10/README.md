# V9 — Reliable asynchronous tasks with Redis Streams

**Goal:** Keep the working V8 principles (Agent A, B, C, PostgreSQL registry, Docker networking, heartbeats), but make task execution *asynchronous*. A client submits a calculation, gets a task ID immediately, and later retrieves the result. If a worker crashes after receiving a message, the message can be reclaimed.

This directory is a **standalone, runnable V9 implementation**, so you do not need to copy files from V8.

## 1. What changed since V8?

| V8 | V9 |
| --- | --- |
| Client waits for `POST /task` to finish | `POST /task` returns HTTP **202** and a task ID |
| Agent A calls B/C over HTTP | Agent A publishes a Redis Stream entry for the selected worker |
| Work tied to a live HTTP call | Work stays queued in Redis until a worker consumes it |
| Failure returns a timeout/error | Pending deliveries can be reclaimed and retried |
| Registry stores agent capabilities | Registry **still** stores agent capabilities and filters stale heartbeats |

## 2. Final architecture — requests **and** responses

```mermaid
flowchart TB
    Client["Client on Mac"]
    subgraph Network["Docker Compose private network"]
      A["Agent A:8000<br/>API / producer"]
      R["Registry:8003"]
      DB[("PostgreSQL:5432<br/>agents, last_seen")]
      Q[("Redis:6379<br/>Streams and results")]
      B["Agent B:8001<br/>calculator worker"]
      C["Agent C:8002<br/>statistics worker"]
      A -->|"1. GET /discover/op"| R
      R -->|"2. SELECT healthy agent"| DB
      DB -.->|"3. Agent registration"| R
      R -.->|"4. Agent identity"| A
      A -->|"5. XADD task into chosen stream"| Q
      Q -.->|"6. Stream ID"| A
      Q -->|"7a. XREADGROUP calculator"| B
      Q -->|"7b. XREADGROUP statistics"| C
      B -->|"8. Result + XACK"| Q
      C -->|"8. Result + XACK"| Q
      B -->|"Register + heartbeat every 5 s"| R
      C -->|"Register + heartbeat every 5 s"| R
    end
    Client -->|"POST /task"| A
    A -.->|"HTTP 202 + task_id"| Client
    Client -->|"GET /task/task_id"| A
    A -->|"Read stored result"| Q
    Q -.->|"Task status / result"| A
    A -.->|"JSON status / result"| Client
```

The HTTP registry response contains an agent name and URL. V9 uses the **agent name** to select a Redis stream; it no longer sends the calculation to the registered URL. The URL remains useful for health/debugging and V8-style direct HTTP tests.

## 3. First principles: what Redis actually does

- **Redis server** holds data structures that multiple independent Python processes access over TCP. It is not a Python dictionary shared across processes.
- **Producer** calls `XADD`, appending a message with an ID to a named stream.
- **Consumer** calls `XREADGROUP`, which delivers a new entry and adds a reference to the group's pending list (**PEL**).
- **`XACK`** removes the *pending reference*, not the stream entry. An entry can be retained after acknowledgement.
- **`XAUTOCLAIM`** gives an old, unacknowledged message to a live worker (15,000 ms minimum idle time in our demo).
- **Results** are stored separately as Redis hashes under `task:<UUID>`, with a one-day expiry; the streams carry input work, not the finished response.

Redis clients encode commands into the Redis serialization protocol (RESP), send bytes over TCP, and decode replies. Redis Stream field values come back as strings, so workers explicitly convert `x` and `y` to floats.

```mermaid
sequenceDiagram
    participant U as Client
    participant A as Agent A
    participant R as Registry / PostgreSQL
    participant Q as Redis
    participant B as Agent B
    U->>A: POST /task {op: ADD, x:3, y:5}
    A->>R: GET /discover/ADD
    R-->>A: calculator is healthy
    A->>Q: HSET task state + XADD tasks:calculator
    Q-->>A: Stream entry ID
    A-->>U: HTTP 202 {task_id, status: queued}
    B->>Q: XREADGROUP tasks:calculator
    Q-->>B: ADD 3 5
    Note over B: Computes 8
    B->>Q: Atomic HSET result + XACK
    U->>A: GET /task/{task_id}
    A->>Q: HGETALL task:{task_id}
    Q-->>A: completed, {result: 8}
    A-->>U: JSON result
```

## 4. Files

```text
agentic-framework-v9/
├── compose.yaml                 # Six services plus two persistent volumes
├── agent_a/
│   ├── agent_a.py               # POST /task, GET /task/{id}
│   ├── Dockerfile
│   └── requirements.txt
├── registry/
│   ├── registry.py              # PostgreSQL-backed service registry
│   ├── Dockerfile
│   └── requirements.txt
├── worker/
│   ├── app.py                   # Shared worker image, configured for B or C
│   ├── Dockerfile
│   └── requirements.txt
└── smoke_test.sh
```

Compose runs **six containers**: PostgreSQL, Redis, registry, Agent A, Agent B and Agent C. B and C reuse one worker implementation configured with separate environment variables and task streams.

## 5. Start and test

**Stop V8 first**, if it is still running, because V9 uses the same host ports (8000–8003). From the V8 directory run `docker compose down` (without `-v`), then change to this V9 directory.

```bash
docker compose config -q
docker compose up --build -d
docker compose ps
```

The registry creates the `agents` table on startup for this educational demo. PostgreSQL and Redis have **separate persistent Docker volumes**. No `.env` file is required here: Compose injects the environment variables.

Submit a calculation:

```bash
curl -i -X POST http://127.0.0.1:8000/task \
  -H 'Content-Type: application/json' \
  -d '{"x":3,"y":5,"op":"ADD"}'
```

Example response (**202 Accepted**):

```json
{"task_id":"YOUR-UUID-HERE","status":"queued","poll":"/task/YOUR-UUID-HERE"}
```

Use the returned ID:

```bash
curl http://127.0.0.1:8000/task/YOUR-UUID-HERE
```

Expected eventual response:

```json
{"task_id":"YOUR-UUID-HERE","status":"completed","op":"ADD","result":{"result":8.0}}
```

Check every operation using the included smoke test (requires `bash`, `curl` and `python3`):

```bash
./smoke_test.sh
```

It submits `ADD`, `SUBTRACT`, `MULTIPLY`, `DIVISION`, `MEAN` and `MAX` for `(3, 5)`. Division returns `0.6`; the mean returns `4.0`. Division by zero returns task status `failed` with an error message instead of crashing the worker.

Inspect the services and Redis group:

```bash
docker compose logs -f agent-a agent-b agent-c
# Another terminal:
docker compose exec redis redis-cli XINFO GROUPS tasks:calculator
docker compose exec redis redis-cli XPENDING tasks:calculator workers
curl http://127.0.0.1:8003/agents
```

## 6. Failure recovery (what the queue adds)

```mermaid
sequenceDiagram
    participant U as Client
    participant A as Agent A
    participant R as Registry
    participant Q as Redis
    participant B as Agent B
    participant B2 as Replacement Agent B
    U->>A: POST /task ADD
    A->>R: Discover calculator
    R-->>A: Calculator available
    A->>Q: XADD task
    A-->>U: HTTP 202 task_id
    B->>Q: XREADGROUP
    Q-->>B: Task delivered, now pending
    Note over B: Worker crashes before acknowledgement
    Note over Q: Pending entry survives worker crash
    Note over R: Heartbeat expires after 15s
    Note over B2: Worker starts / resumes
    B2->>Q: XAUTOCLAIM after 15s idle
    Q-->>B2: Unacknowledged task
    Note over B2: Calculate and save result
    B2->>Q: HSET result + XACK atomically
    U->>A: GET /task/{task_id}
    A->>Q: HGETALL result
    Q-->>A: completed
    A-->>U: Result
```

Our worker checks for stale pending tasks and claims them with `XAUTOCLAIM`. The result write and `XACK` execute in the **same Redis transaction** (`MULTI/EXEC` via a Python pipeline), so a crash before this transaction leaves a recoverable pending entry; after it, both result and acknowledgement exist.

To observe queued work manually:

```bash
docker compose stop agent-b
# Existing healthy discovery will become stale after 15s.
# For a controlled queue-recovery test, first submit a task WHILE Agent B is
# still healthy, then stop Agent B before it completes (e.g. inject a delay).
docker compose start agent-b
```

**Important:** Simply stopping an idle worker and submitting after 15 seconds yields 404 at discovery; that's **correct**, but it tests heartbeat filtering rather than queue recovery. For a deterministic crash-during-processing test you need to deliberately pause processing before `XACK` and kill the worker. The default operations are too fast to reliably interrupt.

## 7. Honest boundaries and what comes next

This version implements a **working educational pipeline**, not production-guaranteed exactly-once execution. It supports queued tasks, consumer-group acknowledgements, stale-message claiming, polling, task state and a Redis AOF volume. The worker's calculations have no external side effects; duplicate execution of a pure calculation is harmless. Real financial or external actions would need more explicit idempotency controls.

Other deliberate limitations: result hashes expire after one day; a queue may grow without stream trimming; Redis persistence settings do not guarantee zero data loss; worker `/health` confirms HTTP responsiveness but not queue-consumer liveness; schema migration and auth are not implemented. Because Agent A checks the registry **before** queuing, new tasks for an unhealthy agent are rejected instead of remaining indefinitely queued.

**V10:** Replace the fixed `op` selection with an LLM-powered planner that maps natural-language requests onto registered capabilities. Keep Redis, PostgreSQL and the V9 worker model underneath.
