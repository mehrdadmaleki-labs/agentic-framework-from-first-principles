import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

app = FastAPI()

REGISTRY_URL = "http://registry:8003"


class TaskRequest(BaseModel):
    x: float
    y: float
    op: str


@app.post("/task")
async def process_task(data: TaskRequest):

    async with httpx.AsyncClient(timeout=5.0) as client:
        try:
            # Step 1: Discover an agent
            response = await client.get(
                f"{REGISTRY_URL}/discover/{data.op}"
            )

            if response.status_code == 404:
                raise HTTPException(
                    status_code=404,
                    detail=f"No healthy agent supports {data.op}"
                )

            response.raise_for_status()

            # Step 2: Extract the agent URL
            agent_url = response.json()["url"]

            # Step 3: Forward the task
            result = await client.post(
                agent_url,
                json=data.model_dump()
            )

            result.raise_for_status()

            # Step 4: Return result to client
            return result.json()

        except httpx.TimeoutException:
            raise HTTPException(
                status_code=504,
                detail="Upstream service timed out"
            )

        except httpx.RequestError:
            raise HTTPException(
                status_code=503,
                detail="Upstream service unavailable"
            )

        except httpx.HTTPStatusError:
            raise HTTPException(
                status_code=502,
                detail="Upstream service returned an error"
            )