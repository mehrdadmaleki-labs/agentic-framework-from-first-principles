from typing import Literal
from pydantic import BaseModel

import math
import re
from collections import Counter

import asyncio
import httpx

import os

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://ollama:11434")
MODEL = "llama3.2:1b"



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



def validate_plan(message: str, plan: TaskPlan) -> TaskPlan:

    # 1. Reject non-finite numbers
    if not math.isfinite(plan.x) or not math.isfinite(plan.y):
        raise ValueError("Operands must be finite numbers")

    # 2. Reject division by zero
    if plan.op == "DIVISION" and plan.y == 0:
        raise ValueError("Division by zero")

    # 3. Extract numbers from the user's request
    numbers = [
        float(n)
        for n in re.findall(
            r"(?<![\w.])[-+]?\d+(?:\.\d+)?",
            message
        )
    ]

    # 4. Require exactly two operands for our toy framework
    if len(numbers) != 2:
        raise ValueError("Expected exactly two numbers")

    # 5. Check that the LLM did not invent or change operands
    if Counter(numbers) != Counter([plan.x, plan.y]):
        raise ValueError("LLM changed the supplied numbers")

    return plan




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

        plan = TaskPlan.model_validate_json(content)

        return validate_plan(message, plan)


if __name__ == "__main__":
    message = "Divide 15 by 3"
    plan = asyncio.run(create_plan(message))
    print(plan.model_dump())