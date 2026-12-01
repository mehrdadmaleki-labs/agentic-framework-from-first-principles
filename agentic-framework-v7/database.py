import os
import psycopg
from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")

with psycopg.connect(DATABASE_URL) as conn:

    with conn.cursor() as cursor:

        capability = "MAX"

        # Step 1: Execute a parameterized SQL query
        cursor.execute(
            """
            SELECT name, url
            FROM agents
            WHERE capabilities ? %s;
            """,
            (capability,)
        )

        # Step 2: Retrieve the first matching record
        agent = cursor.fetchone()

        # Step 3: Print the result
        print(agent)