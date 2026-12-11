"""A FastAPI worker with registration, heartbeat, Redis consumer group and recovery.

The same image runs as Agent B or C, chosen by environment configuration.
"""
import asyncio
import json
import os
import socket
import threading
from contextlib import asynccontextmanager

import httpx
import redis
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

AGENT_NAME = os.environ["AGENT_NAME"]
AGENT_URL = os.environ["AGENT_URL"]
CAPABILITIES = os.environ["CAPABILITIES"].split(",")
STREAM = os.environ["STREAM_NAME"]
REGISTRY_URL = os.environ["REGISTRY_URL"]
REDIS_URL = os.environ["REDIS_URL"]
GROUP = "workers"
CONSUMER = f"{AGENT_NAME}-{socket.gethostname()}"
RECOVERY_IDLE_MS = 15000
RESULT_TTL_SECONDS = 86400


class Calculation(BaseModel):
    op: str
    x: float
    y: float


def execute(op: str, x: float, y: float) -> dict:
    if op not in CAPABILITIES:
        raise ValueError(f"Unsupported operation: {op}")
    if op == "ADD":
        return {"result": x + y}
    if op in ("SUBTRACT", "SUBTRACTION"):
        return {"result": x - y}
    if op == "MULTIPLY":
        return {"result": x * y}
    if op == "DIVISION":
        if y == 0:
            raise ValueError("Division by zero")
        return {"result": x / y}
    if op == "MEAN":
        return {"mean": (x + y) / 2}
    if op == "MAX":
        return {"max": max(x, y)}
    raise ValueError(f"Unsupported operation: {op}")


def process_one(r: redis.Redis, message_id: str, fields: dict):
    task_id = fields["task_id"]
    key = f"task:{task_id}"
    status = r.hget(key, "status")
    if status in ("completed", "failed"):
        r.xack(STREAM, GROUP, message_id)
        return
    if status is None:  # Task state TTL expired; don't run a side effect without state.
        r.xack(STREAM, GROUP, message_id)
        return

    try:
        output = execute(fields["op"], float(fields["x"]), float(fields["y"]))
        new_fields = {"status": "completed", "result": json.dumps(output)}
    except ValueError as error:
        new_fields = {"status": "failed", "error": str(error)}
    # Atomic write + acknowledgement within Redis. Crash before EXEC -> pending task;
    # crash after EXEC -> result saved and message acknowledged.
    with r.pipeline(transaction=True) as pipe:
        pipe.hset(key, mapping=new_fields)
        pipe.expire(key, RESULT_TTL_SECONDS)
        pipe.xack(STREAM, GROUP, message_id)
        pipe.execute()
    print(f"{AGENT_NAME}: {task_id} {new_fields['status']}", flush=True)


def consume_loop(stop: threading.Event):
    r = redis.Redis.from_url(REDIS_URL, decode_responses=True, socket_timeout=5)
    try:
        try:
            r.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
        except redis.exceptions.ResponseError as error:
            if "BUSYGROUP" not in str(error):
                raise

        while not stop.is_set():
            try:
                # Recover entries abandoned by a dead previous worker.
                cursor = "0-0"
                while not stop.is_set():
                    cursor, claimed, _deleted = r.xautoclaim(
                        STREAM, GROUP, CONSUMER,
                        min_idle_time=RECOVERY_IDLE_MS, start_id=cursor, count=10,
                    )
                    for mid, fields in claimed:
                        process_one(r, mid, fields)
                    if cursor == "0-0":
                        break
                # New entries only. GROUP tracks previous deliveries.
                received = r.xreadgroup(GROUP, CONSUMER, {STREAM: ">"}, count=10, block=2000)
                for _stream, messages in received:
                    for mid, fields in messages:
                        process_one(r, mid, fields)
            except redis.RedisError as error:
                print(f"Redis worker error: {error}", flush=True)
                stop.wait(2)
    finally:
        r.close()


async def heartbeat(client: httpx.AsyncClient):
    while True:
        try:
            res = await client.post(f"{REGISTRY_URL}/heartbeat/{AGENT_NAME}")
            if res.status_code == 404:
                await register(client)
            else:
                res.raise_for_status()
        except httpx.HTTPError as error:
            print(f"Heartbeat error: {error}", flush=True)
        await asyncio.sleep(5)


async def register(client: httpx.AsyncClient):
    res = await client.post(f"{REGISTRY_URL}/register", json={
        "name": AGENT_NAME, "url": AGENT_URL, "capabilities": CAPABILITIES,
    })
    res.raise_for_status()


@asynccontextmanager
async def lifespan(app: FastAPI):
    stop = threading.Event()
    async with httpx.AsyncClient(timeout=5.0) as client:
        await register(client)
        worker = threading.Thread(target=consume_loop, args=(stop,), daemon=True)
        worker.start()
        beat = asyncio.create_task(heartbeat(client))
        try:
            yield
        finally:
            beat.cancel()
            try:
                await beat
            except asyncio.CancelledError:
                pass
            stop.set()
            await asyncio.to_thread(worker.join, 6)


app = FastAPI(lifespan=lifespan)


@app.get("/health")
async def health():
    return {"status": "healthy", "agent": AGENT_NAME}


@app.post("/calculate" if AGENT_NAME == "calculator" else "/statistics")
async def calculate(data: Calculation):
    try:
        return execute(data.op, data.x, data.y)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
