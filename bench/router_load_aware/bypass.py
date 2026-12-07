"""Send a fixed number of requests directly to one replica."""

import asyncio
import random
import sys

import aiohttp


async def worker(session, endpoint, words, max_tokens, model, seed):
    rng = random.Random(seed)
    tail = " sea" * words
    while True:
        body = {
            "model": model,
            "messages": [{"role": "user", "content": f"{rng.random()}{tail}"}],
            "max_tokens": max_tokens,
            "ignore_eos": True,
        }
        async with session.post(endpoint, json=body) as response:
            response.raise_for_status()
            await response.read()


async def main(url, concurrency, words, max_tokens, model):
    timeout = aiohttp.ClientTimeout(total=600)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        await asyncio.gather(
            *(
                worker(
                    session,
                    f"{url}/v1/chat/completions",
                    int(words),
                    int(max_tokens),
                    model,
                    index,
                )
                for index in range(int(concurrency))
            )
        )


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:]))
