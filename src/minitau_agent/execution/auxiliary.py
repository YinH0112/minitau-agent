import asyncio

from minitau_agent.async_iterators import closing_async_iterator
from minitau_agent.cancellation import CancellationToken
from minitau_agent.message import UserMessage
from minitau_agent.provider import ModelProvider
from minitau_agent.provider_events import AssistantDoneEvent


async def request_json(
    provider: ModelProvider,
    model: str,
    system: str,
    prompt: str,
    timeout: float,
    signal: CancellationToken | None,
) -> str:
    """Close the provider iterator even if a non-cooperative stream is cancelled."""

    async def read() -> str:
        stream = provider.stream_response(
            model=model,
            system=system,
            messages=[UserMessage(content=prompt)],
            tools=[],
            signal=signal,
        )
        async with closing_async_iterator(stream):
            async for event in stream:
                if isinstance(event, AssistantDoneEvent) and event.message.stop_reason == "stop":
                    return event.message.text
        raise ValueError("No auxiliary result")

    async def monitor() -> str:
        task = asyncio.create_task(read())
        try:
            while not task.done():
                if signal and signal.is_cancelled():
                    raise ValueError("Cancelled")
                await asyncio.wait({task}, timeout=0.03)
            return task.result()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    if signal and signal.is_cancelled():
        raise ValueError("Cancelled")
    return await asyncio.wait_for(monitor(), timeout=timeout)
