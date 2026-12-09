import redis

# Connect to Redis running in Docker
r = redis.Redis(
    host="127.0.0.1",
    port=6379,
    decode_responses=True
)

task = {
    "op": "ADD",
    "x": 3,
    "y": 5
}

# Append the task to the Redis Stream
message_id = r.xadd("tasks", task)

print("Task published:", message_id)