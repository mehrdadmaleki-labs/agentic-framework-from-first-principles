import redis

r = redis.Redis(
    host="127.0.0.1",
    port=6379,
    decode_responses=True
)

STREAM = "tasks_v93"
GROUP = "workers"
CONSUMER = "recovery-worker"

next_id, messages, deleted_ids = r.xautoclaim(
    name=STREAM,
    groupname=GROUP,
    consumername=CONSUMER,
    min_idle_time=15000,
    start_id="0-0",
    count=10
)

print("Recovered messages:", messages)

for message_id, task in messages:

    x = float(task["x"])
    y = float(task["y"])
    op = task["op"]

    if op == "ADD":
        result = x + y
    elif op == "MULTIPLY":
        result = x * y
    else:
        print("Unsupported operation")
        continue

    print("Recovered result:", result)

    # Acknowledge only after successful processing
    r.xack(STREAM, GROUP, message_id)

    print("Acknowledged:", message_id)