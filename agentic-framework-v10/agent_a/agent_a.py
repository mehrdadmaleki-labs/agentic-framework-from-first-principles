"""Client-facing API: discover, enqueue, return task ID, poll for result."""
import json
import os
from contextlib import asynccontextmanager
from uuid import uuid4

import httpx
import redis.asyncio as redis
from redis.exceptions import RedisError
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

REGISTRY_URL = os.environ["REGISTRY_URL"]
REDIS_URL = os.environ["REDIS_URL"]
STREAMS = {"calculator": "tasks:calculator", "statistics": "tasks:statistics"}
RESULT_TTL_SECONDS = 86400



class TaskRequest(BaseModel):
    x: float
    y: float
    op: str


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.redis = redis.from_url(REDIS_URL, decode_responses=True)
    async with httpx.AsyncClient(timeout=5.0) as client:
        app.state.http = client
        try:
            yield
        finally:
            await app.state.redis.aclose()


app = FastAPI(lifespan=lifespan)


@app.get("/health")
async def health():
    await app.state.redis.ping()
    return {"status": "healthy"}


@app.post("/task", status_code=202)
async def submit_task(data: TaskRequest):
    try:
        response = await app.state.http.get(f"{REGISTRY_URL}/discover/{data.op}")
        if response.status_code == 404:
            raise HTTPException(404, f"No healthy agent supports {data.op}")
        response.raise_for_status()
    except httpx.HTTPError as error:
        raise HTTPException(503, f"Registry unavailable: {error.__class__.__name__}") from error

    agent_name = response.json()["name"]
    stream = STREAMS.get(agent_name)
    if not stream:
        raise HTTPException(422, f"No queue configured for agent {agent_name}")

    task_id = str(uuid4())
    key = f"task:{task_id}"
    # Atomic Redis transaction: create task record and append a stream entry together.
    try:
        async with app.state.redis.pipeline(transaction=True) as pipe:
            pipe.hset(key, mapping={"status": "queued", "op": data.op, "agent": agent_name})
            pipe.expire(key, RESULT_TTL_SECONDS)
            pipe.xadd(stream, {"task_id": task_id, "op": data.op, "x": str(data.x), "y": str(data.y)})
            await pipe.execute()
    except RedisError as error:
        raise HTTPException(503, "Task queue unavailable") from error

    return {"task_id": task_id, "status": "queued", "poll": f"/task/{task_id}"}


@app.get("/task/{task_id}")
async def get_task(task_id: str):
    try:
        entry = await app.state.redis.hgetall(f"task:{task_id}")
    except RedisError as error:
        raise HTTPException(503, "Result store unavailable") from error
    if not entry:
        raise HTTPException(404, "Task not found or expired")
    output = {"task_id": task_id, "status": entry["status"], "op": entry["op"]}
    if "result" in entry:
        output["result"] = json.loads(entry["result"])
    if "error" in entry:
        output["error"] = entry["error"]
    return output


from planner import create_plan
from pydantic import ValidationError


class NaturalTaskRequest(BaseModel):
    message: str


@app.post("/natural-task", status_code=202)
async def natural_task(data: NaturalTaskRequest):

    # Step 1: Ask Llama to create a structured plan
    try:
        plan = await create_plan(data.message)

    except (httpx.HTTPError, ValidationError, ValueError, KeyError) as error:
        raise HTTPException(
            status_code=422,
            detail=f"Could not create a valid plan: {str(error)}"
        )

    # Step 2: Check basic semantic validity
    if plan.op == "DIVISION" and plan.y == 0:
        raise HTTPException(
            status_code=422,
            detail="Division by zero"
        )

    # Step 3: Convert the plan to our existing TaskRequest
    task = TaskRequest(**plan.model_dump())

    # Step 4: Reuse the V9 queue-based task submission
    return await submit_task(task)