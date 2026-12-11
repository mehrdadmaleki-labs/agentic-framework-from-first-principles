from typing import Literal
from pydantic import BaseModel

class TaskPlan(BaseModel):
    op: Literal[
        "ADD",
        "SUBTRACT",
        "MULTIPLY",
        "DIVISION",
        "MEAN",
        "MAX"
    ]
    x: float
    y: float

import asyncio
import httpx

OLLAMA_URL = "http://127.0.0.1:11435"
MODEL = "llama3.2:1b"

async def create_plan(message: str) -> TaskPlan:

    async with httpx.AsyncClient(timeout=120.0) as client:
        response = await client.post(
            f"{OLLAMA_URL}/api/chat",
            json={
                "model": MODEL,
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "Convert the user's request into a task. "
                            "Only use operations ADD, SUBTRACT, "
                            "MULTIPLY, DIVISION, MEAN, MAX. "
                            "Extract x and y accurately. "
                            "Do not invent missing numbers."
                        )
                    },
                    {
                        "role": "user",
                        "content": message
                    }
                ],
                "format": TaskPlan.model_json_schema(),
                "stream": False,
                "options": {"temperature": 0}
            }
        )

        response.raise_for_status()

        content = response.json()["message"]["content"]

        return TaskPlan.model_validate_json(content)


if __name__ == "__main__":
    message = "Divide 15 by 3"
    plan = asyncio.run(create_plan(message))
    print(plan.model_dump())