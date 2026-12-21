"""Serialization helpers for state-changing domain operations."""

import asyncio
from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Any, Protocol, TypeVar, cast

from domain.errors import ConfigRollbackError
from domain.models import SingBoxConfig
from domain.ports import IConfigStore, IContainerRuntime


class _MutationOwner(Protocol):
    _mutation_lock: asyncio.Lock


Mutation = TypeVar("Mutation", bound=Callable[..., Awaitable[Any]])


def serialized_mutation(method: Mutation) -> Mutation:
    """Run one mutation at a time for a shared service instance."""

    @wraps(method)
    async def wrapped(
        self: _MutationOwner,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        async with self._mutation_lock:
            return await method(self, *args, **kwargs)

    return cast(Mutation, wrapped)


async def finish_before_cancel(task: asyncio.Task[None]) -> None:
    """Keep the mutation lock until the write or rollback finishes."""
    cancelled = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            cancelled = exc
    task.result()
    if cancelled is not None:
        raise cancelled


async def commit_config(
    store: IConfigStore,
    runtime: IContainerRuntime,
    config: SingBoxConfig,
) -> None:
    """Snapshot the persisted state once, immediately before saving a change."""
    backup = await store.backup()
    try:
        await store.save(config)
        await runtime.reload()
    except (Exception, asyncio.CancelledError):
        await finish_before_cancel(
            asyncio.create_task(_rollback(store, runtime, backup))
        )
        raise


async def _rollback(
    store: IConfigStore,
    runtime: IContainerRuntime,
    backup: str,
) -> None:
    try:
        await store.restore(backup)
        await runtime.reload()
    except Exception as error:
        raise ConfigRollbackError(
            "The previous VPN configuration could not be recovered."
        ) from error


__all__ = ("commit_config", "finish_before_cancel", "serialized_mutation")
