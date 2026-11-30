"""Await durable archive I/O without leaving threads around image acquisition.

Image acquisition owns a single-threaded fork boundary. A loop-local gate keeps
that boundary separate from short-lived archive workers; cancellation drains the
current write before releasing the gate or closing a journal.
"""

import asyncio
from contextlib import asynccontextmanager
from contextvars import copy_context
import threading


def _gate():
    loop = asyncio.get_running_loop()
    gate = getattr(loop, "_sa_review_durable_io_gate", None)
    if gate is None:
        gate = asyncio.Lock()
        loop._sa_review_durable_io_gate = gate
    return gate


@asynccontextmanager
async def image_section():
    async with _gate():
        yield


async def durable(function, *args, **kwargs):
    async with _gate():
        loop, context = asyncio.get_running_loop(), copy_context()
        future = loop.create_future()
        def complete(result, error):
            worker.join()
            if error is None:
                future.set_result(result)
            else:
                future.set_exception(error)
        def run():
            result, error = None, None
            try:
                result = context.run(function, *args, **kwargs)
            except BaseException as exc:
                error = exc
            loop.call_soon_threadsafe(complete, result, error)
        worker = threading.Thread(target=run, name="sa-review-durable-io")
        worker.start()
        cancellation = None
        while True:
            try:
                result = await asyncio.shield(future)
                break
            except asyncio.CancelledError as exc:
                cancellation = exc
                if future.done():
                    result = future.result()
                    break
        if cancellation is not None:
            raise cancellation
        return result
