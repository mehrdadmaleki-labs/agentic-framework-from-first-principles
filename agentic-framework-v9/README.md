# V9 — Reliable Asynchronous Messaging with Redis Streams

> **Status:** V9.1 — conceptual foundations and initial Redis CLI experiment. Python producers/consumers, consumer-group recovery, result tracking, and Compose integration are **planned**, not yet implemented.
>
> **Learning objective:** Understand each layer from first principles, rather than treating Redis as a black box.

## 1. Why V9 exists: a limitation of V8

In **V8**, a client sent an HTTP request to **Agent A**, which discovered Agent B/C through the registry and waited for that agent to answer. This works well for quick calculations, but long-running work keeps the request open and can fail if an agent crashes or a network timeout occurs.

```mermaid
sequenceDiagram
    participant Client
    participant A as Agent A
    participant B as Agent B
    Client->>A: POST /task {op: ADD, x: 3, y: 5}
    A->>B: POST /calculate
    Note over A,B: Agent A waits for the response
    B-->>A: {result: 8}
    A-->>Client: {result: 8}
```

**V9 idea:** Separate *submitting work* from *executing work*. Agent A places a message into a Redis Stream. A worker reads and processes it independently. The client can retrieve its result later.

```mermaid
flowchart TB
    Client["Client"] -->|"POST /task"| A["Agent A: producer"]
    A -->|"XADD: append task"| Stream[("Redis Stream: tasks")]
    A -.->|"Return task ID promptly"| Client
    Stream -->|"Worker reads message"| B["Agent B: consumer"]
    B -->|"Write result and status"| Results[("Result store")]
    B -->|"XACK: acknowledge"| Stream
    Client -->|"GET /task/{id}"| A
    A -->|"Lookup status/result"| Results
    Results -.->|"Status or result"| A
    A -.->|"Response"| Client
```

*This is the target architecture, not current running V9 code.* A queue does not run Python calculations itself; a worker does.

## 2. First principles: what is Redis?

**Redis** is a server that primarily stores data in RAM and accepts commands over a network (usually TCP port **6379**). Redis offers data structures such as strings, hashes, lists, sets, sorted sets, and **Streams**. It can also persist data to disk, depending on configuration.

Why a server? Two Python processes do **not** share local variables:

```python
# Agent A process
request = {"op": "ADD", "x": 3, "y": 5}

# Agent B process
# This process cannot directly access Agent A's Python variable.
```

A separate Redis process provides shared state and a messaging interface:

```mermaid
flowchart LR
    A["Agent A: separate Python process"] -->|"Write message over TCP"| R[("Redis server")]
    R -->|"Read message over TCP"| B["Agent B: separate Python process"]
```

### Redis vs PostgreSQL in our framework

| Question | PostgreSQL (V7–V8) | Redis (V9) |
|---|---|---|
| Main model | Relational tables, SQL, transactions | Key-based data structures and commands |
| Typical role here | Persistent agent registrations, capabilities, `last_seen` | Task messages, delivery tracking, potentially results |
| Storage | Disk-backed with memory caching | Primarily memory; optional disk persistence |
| Built-in stream message operations? | Requires a queue design or extension | Yes: Redis Streams |

**Neither is universally better.** PostgreSQL can implement a job queue too. Redis Streams is chosen here to learn messaging, consumer groups, acknowledgements, and task recovery explicitly.

## 3. Start Redis inside Docker

For the first experiment, we run Redis by itself rather than adding all V8 services immediately.

```bash
docker run -d \
  --name agent-redis \
  -p 6379:6379 \
  redis:8
```

| Part | First-principles meaning |
|---|---|
| `docker run` | Create and start a container from an image |
| `-d` | Detached mode: terminal returns while Redis keeps running |
| `--name agent-redis` | Human-readable container name |
| `-p 6379:6379` | Publish host port 6379 to container port 6379 |
| `redis:8` | Image name and version tag; **not** the container ID |

Open the client **inside the running container**:

```bash
docker exec -it agent-redis redis-cli
```

- `docker exec` starts a command in an existing container.
- `-i` keeps standard input attached; `-t` allocates a terminal.
- `redis-cli` is a **client program**; the Redis server is a **different process**.

Inside `redis-cli`:

```redis
PING
```

Expected answer: `PONG`. This confirms that the client can send a command and receive a server response.

> **Persistence caveat:** This introductory `docker run` does not configure a named data volume or explicit persistence guarantees. We will address durable task storage and failure scenarios when integrating Compose.

## 4. Redis data: a key-value store with richer structures

A simple string key:

```redis
SET task:123 pending
GET task:123
```

This stores and retrieves one value. But a task system needs *many* messages in sequence, distinct message IDs, and a way to track their consumption. That's where Streams help.

### What is a Redis Stream?

A Stream is an append-ordered sequence of **entries**. Each entry contains an **ID** and **field–value pairs**.

```mermaid
flowchart TB
    S[("Redis Stream: tasks")]
    S --> M1["ID 1000-0 | op=ADD, x=3, y=5"]
    S --> M2["ID 1001-0 | op=MEAN, x=3, y=5"]
    S --> M3["ID 1002-0 | op=MULTIPLY, x=4, y=6"]
```

The IDs above are **illustrative**. Automatically generated IDs normally have a millisecond-time component and sequence component, for example `1765000000000-0`.

### Append a task: `XADD`

Inside `redis-cli`:

```redis
XADD tasks * op ADD x 3 y 5
```

| Token | Meaning |
|---|---|
| `XADD` | Append an entry to a Stream |
| `tasks` | Stream key; Redis creates it if needed |
| `*` | Ask Redis to generate the entry ID |
| `op ADD` | Field `op` with value `ADD` |
| `x 3` / `y 5` | Two more field–value pairs |

Redis returns the new entry ID. **Redis does not automatically calculate `3 + 5`.** It only stores the task message.

### Inspect messages: `XRANGE`

```redis
XRANGE tasks - +
```

- `-`: start at the smallest possible ID.
- `+`: end at the largest possible ID.
- Here it returns **all currently retained stream entries**.

Append a second task and inspect again:

```redis
XADD tasks * op MEAN x 3 y 5
XRANGE tasks - +
```

**Important:** The values `3` and `5` were sent as Redis protocol arguments, not typed Python integers. A Python consumer must parse them into suitable numeric types.

## 5. What travels on the wire? Python → Redis → Python

The Python dictionary is **not** transmitted as an in-memory Python object. A Redis client library encodes a Redis command into **RESP** (Redis Serialization Protocol), sends bytes over a **TCP socket**, then decodes Redis's response.

```mermaid
flowchart TD
    P["Python data: {'op':'ADD','x':3,'y':5}"]
    E["Redis client: convert data into XADD command arguments"]
    S["RESP: serialized protocol bytes"]
    T["TCP socket: deliver bytes"]
    R[("Redis server: parse command and append entry")]
    T2["TCP response bytes: entry ID or message data"]
    D["Python client: decode bytes into Python values"]
    W["Worker: parse numbers and compute 3 + 5 = 8"]
    P --> E --> S --> T --> R --> T2 --> D --> W
```

This parallels V1–V2 (Python values → serialization → bytes → TCP → decoding), except Redis provides a ready-made server and command protocol. The exact encoding/decoding behavior in Python will depend on our Redis client configuration.

## 6. Why read/acknowledge are separate operations

A simple read is not enough for failure recovery. A consumer might **receive** a task but crash **before completing** it.

Redis consumer groups let multiple workers divide work and track messages delivered but not yet acknowledged.

| Command | Role |
|---|---|
| `XREADGROUP` | Read through a consumer group; newly delivered messages become pending |
| `XACK` | Acknowledge successful processing for that group; remove from its pending list |
| `XAUTOCLAIM` | Allow another worker to claim messages that have been pending for sufficiently long |

```mermaid
sequenceDiagram
    participant A as Agent A (producer)
    participant R as Redis Stream / consumer group
    participant B as Agent B (consumer)
    participant C as Recovery worker
    A->>R: XADD task: ADD 3 5
    R-->>A: Entry ID
    B->>R: XREADGROUP
    R-->>B: Task
    Note over B: Crash before result or XACK
    Note over R: Task remains pending
    C->>R: XAUTOCLAIM stale pending task
    R-->>C: Same task
    C->>C: Compute result = 8
    C->>R: Save result
    C->>R: XACK entry ID
    Note over R: No longer pending for this group
```

**Important limits:**

- `XACK` does **not** delete the underlying stream entry by itself.
- A worker can finish a task and crash *before* acknowledging it. Another worker may then process it again: **at-least-once**, not exactly-once, processing.
- We'll use **idempotency** (safe handling of repeated task IDs), task-state storage, and recovery logic to make this robust.
- A Stream is not an unlimited archive: retention and memory use need management.

## 7. CLI experiment checklist

Run in `redis-cli`:

```redis
PING
XADD tasks * op ADD x 3 y 5
XADD tasks * op MEAN x 3 y 5
XRANGE tasks - +
```

Expected observations:

1. `PING` returns `PONG`.
2. Each `XADD` returns a distinct message ID.
3. `XRANGE` shows both tasks and their fields.
4. **No calculation occurs yet**: we have not written a worker.

Useful Docker commands:

```bash
docker ps                         # See running containers
docker logs agent-redis           # Inspect Redis server output
docker stop agent-redis           # Stop the container
docker start agent-redis          # Restart the same container
```

## 8. Evolution and next milestones

| Stage | Goal | Status |
|---|---|---|
| **V9.1** | Redis fundamentals, Docker, `PING` / `XADD` / `XRANGE` | Explained; CLI test to verify |
| V9.2 | Minimal Python producer and consumer; bytes and RESP | Next |
| V9.3 | Agent A publishes tasks instead of waiting for Agent B/C | Planned |
| V9.4 | Agents B/C read their supported task types | Planned |
| V9.5 | Task IDs, status, result retrieval | Planned |
| V9.6 | Consumer groups, acknowledgements, redelivery, idempotency | Planned |
| V9.7 | Full Docker Compose integration, failure tests and final README | Planned |

### Keep the design distinction clear

- **V8:** A service **calls** another service over HTTP and waits for a response.
- **V9:** A service **submits work** to a stream; an independent worker processes it, and the client retrieves the result later.

The next implementation is intentionally small: one **Python producer** appending a task and one **Python consumer** reading it. We will inspect serialization, TCP/RESP, message IDs, and the transition from Redis field values back to Python types before integrating FastAPI or the other Docker containers.
