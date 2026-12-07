import asyncio
import httpx
from contextlib import asynccontextmanager

from fastapi import FastAPI

REGISTRY_URL = "http://registry:8003"
AGENT_NAME = "statistics"
HEARTBEAT_INTERVAL = 5


async def heartbeat_loop(client: httpx.AsyncClient):
    while True:
        try:
            response = await client.post(
                f"{REGISTRY_URL}/heartbeat/{AGENT_NAME}"
            )
            response.raise_for_status()
            print(f"Heartbeat sent: {AGENT_NAME}")

        except httpx.HTTPError as e:
            print(f"Heartbeat failed: {e}")

        await asyncio.sleep(HEARTBEAT_INTERVAL)

@asynccontextmanager
async def lifespan(app: FastAPI):

    async with httpx.AsyncClient(timeout=5.0) as client:

        # 1. Register Agent B
        registration = {
            "name": "statistics",
            "url": "http://agent-c:8002/statistics",
            "capabilities": ["MEAN", "MAX"]
        }

        response = await client.post(
            f"{REGISTRY_URL}/register",
            json=registration
        )
        response.raise_for_status()

        print("Agent B registered")

        # 2. Start automatic heartbeats
        heartbeat_task = asyncio.create_task(
            heartbeat_loop(client)
        )

        try:
            # 3. FastAPI starts serving requests
            yield

        finally:
            # 4. Stop heartbeat task on shutdown
            heartbeat_task.cancel()

            try:
                await heartbeat_task
            except asyncio.CancelledError:
                pass

            print("Agent B stopped")

app = FastAPI(lifespan=lifespan)

from pydantic import BaseModel
from fastapi import HTTPException


class StatisticsRequest(BaseModel):
    x: float
    y: float
    op: str


@app.post("/statistics")
def statistics(data: StatisticsRequest):

    if data.op == "MEAN":
        return {"mean": (data.x + data.y) / 2}

    elif data.op == "MAX":
        return {"max": max(data.x, data.y)}

    else:
        raise HTTPException(
            status_code=400,
            detail="Unsupported operation"
        )

@app.get("/health")
def health():
    return {"status": "healthy", "agent": "statistics"}