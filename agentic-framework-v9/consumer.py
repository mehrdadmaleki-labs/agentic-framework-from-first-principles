import redis

r = redis.Redis(
    host="127.0.0.1",
    port=6379,
    decode_responses=True
)

messages = r.xread(
    streams={"tasks": "0-0"},
    count=1
)

for stream_name, entries in messages:
    for message_id, task in entries:

        print("Message ID:", message_id)
        print("Received:", task)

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

        print("Result:", result)