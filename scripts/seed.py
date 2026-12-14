"""Act as a storage node: PUT N employees through the proxy.

    python -m scripts.seed --url http://localhost:8080 --count 200
"""
import argparse
import asyncio
import random

import aiohttp

DEPARTMENTS = ["IT", "HR", "Finance", "Sales", "Logistics"]
FIRST = ["Ion", "Maria", "Andrei", "Elena", "Mihai", "Ana", "Victor", "Irina"]
LAST = ["Popescu", "Rusu", "Ceban", "Lungu", "Munteanu", "Botnaru", "Cojocaru"]


def make_employee(i: int, rng: random.Random) -> dict:
    first, last = rng.choice(FIRST), rng.choice(LAST)
    return {"id": i, "firstName": first, "lastName": last, "department": rng.choice(DEPARTMENTS),
            "position": rng.choice(["Developer", "Analyst", "Manager", "Engineer"]),
            "salary": rng.randrange(800, 6000), "email": f"{first.lower()}.{last.lower()}{i}@example.com"}


async def main(url: str, count: int, concurrency: int) -> None:
    rng = random.Random(42)  # same data on every run -> PUT is idempotent
    semaphore = asyncio.Semaphore(concurrency)
    outcomes: dict[str, int] = {}

    async def put(session, i):
        async with semaphore, session.put(f"{url}/v1/employee", json=make_employee(i, rng)) as response:
            key = response.headers.get("X-Write-Outcome", str(response.status))
            outcomes[key] = outcomes.get(key, 0) + 1

    async with aiohttp.ClientSession() as session:
        await asyncio.gather(*(put(session, i) for i in range(1, count + 1)))
    print(f"PUT {count} employees: {outcomes}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8080")
    parser.add_argument("--count", type=int, default=200)
    parser.add_argument("--concurrency", type=int, default=10)
    args = parser.parse_args()
    asyncio.run(main(args.url.rstrip("/"), args.count, args.concurrency))
