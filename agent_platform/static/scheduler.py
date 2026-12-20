"""Parallelize independent reference queues; each owns its ordered file list."""
import asyncio


async def run_groups(groups, review_group, concurrency):
    remaining = iter(groups)

    async def consume():
        for group in remaining:
            await review_group(group)

    tasks = [asyncio.create_task(consume()) for _ in range(min(len(groups), concurrency))]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
