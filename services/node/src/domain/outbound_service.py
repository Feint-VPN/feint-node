"""Manage authenticated sing-box outbounds."""

from __future__ import annotations

import asyncio

from domain.constants import OUTBOUND_PREFIX
from domain.errors import (
    OutboundInUseError,
    OutboundNotFoundError,
    OutboundUserNotFoundError,
)
from domain.models import (
    Hysteria2OutboundConfig,
    ManagedOutboundConfig,
    Outbound,
    SingBoxConfig,
)
from domain.mutation import commit_config, serialized_mutation
from domain.ports import IConfigStore, IContainerRuntime


class OutboundService:
    def __init__(
        self,
        store: IConfigStore,
        runtime: IContainerRuntime,
        mutation_lock: asyncio.Lock | None = None,
    ) -> None:
        self._store = store
        self._runtime = runtime
        self._mutation_lock = mutation_lock or asyncio.Lock()

    @serialized_mutation
    async def set(self, outbound_id: str, value: ManagedOutboundConfig) -> None:
        config = await self._store.load()
        self._require_users(config, value.auth_users)
        tag = f"{OUTBOUND_PREFIX}{outbound_id}"
        outbound_changed = self._replace_outbound(config, tag, value)
        routes_changed = config.route.assign_users(tag, value.auth_users, replace=True)
        if outbound_changed or routes_changed:
            await commit_config(self._store, self._runtime, config)

    @serialized_mutation
    async def delete(self, outbound_id: str) -> None:
        config = await self._store.load()
        outbound = self._require_outbound(config, outbound_id)
        if config.route.final == outbound.tag or any(
            rule.outbound == outbound.tag for rule in config.route.rules
        ):
            raise OutboundInUseError(f"Outbound is still used: {outbound_id}")
        config.outbounds.remove(outbound)
        await commit_config(self._store, self._runtime, config)

    async def add_user(self, outbound_id: str, user_id: str) -> None:
        await self.add_users(outbound_id, {user_id})

    @serialized_mutation
    async def add_users(self, outbound_id: str, user_ids: set[str]) -> None:
        config = await self._store.load()
        outbound = self._require_outbound(config, outbound_id)
        self._require_users(config, user_ids)
        if config.route.assign_users(outbound.tag, user_ids):
            await commit_config(self._store, self._runtime, config)

    async def remove_user(self, outbound_id: str, user_id: str) -> None:
        await self.remove_users(outbound_id, {user_id})

    @serialized_mutation
    async def remove_users(self, outbound_id: str, user_ids: set[str]) -> None:
        config = await self._store.load()
        outbound = self._require_outbound(config, outbound_id)
        if config.route.remove_users(user_ids, outbound=outbound.tag):
            await commit_config(self._store, self._runtime, config)

    @staticmethod
    def _require_outbound(config: SingBoxConfig, outbound_id: str) -> Outbound:
        tag = f"{OUTBOUND_PREFIX}{outbound_id}"
        for outbound in config.outbounds:
            if outbound.tag == tag:
                return outbound
        raise OutboundNotFoundError(f"Outbound not found: {outbound_id}")

    @staticmethod
    def _require_users(config: SingBoxConfig, users: set[str]) -> None:
        if missing := users - config.usernames:
            raise OutboundUserNotFoundError(
                f"Users not found: {', '.join(sorted(missing))}"
            )

    @staticmethod
    def _replace_outbound(
        config: SingBoxConfig, tag: str, value: ManagedOutboundConfig
    ) -> bool:
        """Replace API-owned fields, retaining extensions for the same protocol."""
        data = value.model_dump(
            exclude={"auth_users", "password", "obfs"}, exclude_none=True
        )
        if value.password is not None:
            data["password"] = value.password.get_secret_value()
        if isinstance(value, Hysteria2OutboundConfig) and value.obfs:
            data["obfs"] = {
                "type": value.obfs.type,
                "password": value.obfs.password.get_secret_value(),
            }
        for index, current in enumerate(config.outbounds):
            if current.tag != tag:
                continue
            if current.type == value.type:
                previous = current.model_extra or {}
                for key in ("tls", "obfs"):
                    if key in data and isinstance(previous.get(key), dict):
                        data[key] = {**previous[key], **data[key]}
                data.update(
                    current.model_dump(exclude={"tag", *type(value).model_fields})
                )
            outbound = Outbound(tag=tag, **data)
            if current == outbound:
                return False
            config.outbounds[index] = outbound
            return True
        config.outbounds.append(Outbound(tag=tag, **data))
        return True
