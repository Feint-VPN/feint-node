"""Captured production user-service contracts with real temporary state files."""

import asyncio
import json
import os
import sys
import tempfile
import threading
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services/node/src"))

from adapters.docker_runtime import NoopRuntime
from adapters.singbox_file_store import SingBoxFileStore
from adapters.url_builder import UrlBuilder
from api.depends import authentication, runtime
from domain.errors import OutboundInUseError, SingBoxReloadError, UserNotFoundError
from domain.models import RouteRule, SingBoxConfig, SocksOutboundConfig
from domain.outbound_service import OutboundService
from domain.user_service import UserService


class ProductionUserContract(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        self.store = SingBoxFileStore(str(root / "config.json"), str(root / "backups"))
        await self.store.save(
            SingBoxConfig.model_validate(
                {
                    "log": {},
                    "inbounds": [
                        {
                            "type": protocol,
                            "tag": tag,
                            "listen": "127.0.0.1",
                            "listen_port": port,
                        }
                        for protocol, tag, port in (
                            ("vless", "vless-reality-in", 20001),
                            ("hysteria2", "hysteria2-in", 20002),
                        )
                    ],
                    "outbounds": [{"type": "direct", "tag": "direct"}],
                    "route": {},
                }
            )
        )
        self.runtime = NoopRuntime()
        lock = asyncio.Lock()
        self.service = UserService(
            self.store, self.runtime, UrlBuilder("", "", "node.test"), lock
        )
        self.routes = OutboundService(self.store, self.runtime, lock)
        self.socks = SocksOutboundConfig(server="localhost", server_port=1080)

    async def asyncTearDown(self):
        self.directory.cleanup()

    async def test_bulk_creation_is_idempotent_and_preserves_credentials(self):
        users = [("first", None, None), ("second", None, None)]
        self.assertEqual(await self.service.create_users(users), 2)
        before = (await self.store.load()).model_dump()
        backups = await asyncio.to_thread(
            lambda: sorted(self.store.backup_dir.glob("config_*.json"))
        )
        self.assertEqual(await self.service.create_users(users), 0)
        self.assertEqual((await self.store.load()).model_dump(), before)
        self.assertEqual(
            await asyncio.to_thread(
                lambda: sorted(self.store.backup_dir.glob("config_*.json"))
            ),
            backups,
        )

    async def test_concurrent_creation_does_not_lose_users(self):
        names = {f"user-{index}" for index in range(10)}
        await asyncio.gather(*(self.service.create_user(name) for name in names))
        for inbound in (await self.store.load()).inbounds:
            self.assertEqual({user.name for user in inbound.users}, names)

    async def test_delete_checks_every_reference(self):
        await self.routes.set("vpn", self.socks)
        config = await self.store.load()
        tag = "outbound:vpn"
        config.route.rules = [
            RouteRule(outbound=tag, port=[443]),
            RouteRule(outbound=tag, auth_user=["alice"]),
        ]
        for final in ("direct", tag):
            config.route.final = final
            await self.store.save(config)
            with self.assertRaises(OutboundInUseError):
                await self.routes.delete("vpn")
            config.route.rules.clear()

    async def test_multi_rule_transfer_and_removal_preserve_other_rules(self):
        await self.service.create_users(
            [(name, None, None) for name in ("alice", "bob", "eve")]
        )
        await self.routes.set("vpn", self.socks)
        config = await self.store.load()
        tag = "outbound:vpn"
        foreign = [
            RouteRule(outbound="direct", auth_user=["bob"]),
            RouteRule(outbound=tag, port=[80]),
        ]
        config.route.rules = [
            *foreign,
            RouteRule(outbound=tag, auth_user=["alice"]),
            RouteRule(outbound=tag, auth_user=["bob", "eve"], domain_suffix=[".test"]),
            RouteRule(outbound="outbound:old", auth_user=["bob"]),
        ]
        await self.store.save(config)
        await self.routes.add_users("vpn", {"bob"})
        self.assertEqual((await self.store.load()).route.rules, config.route.rules[:-1])
        await self.routes.remove_users("vpn", {"alice", "bob"})
        self.assertEqual(
            (await self.store.load()).route.rules,
            [
                *foreign,
                RouteRule(outbound=tag, auth_user=["eve"], domain_suffix=[".test"]),
            ],
        )
        await self.service.delete_user("bob")
        await self.service.delete_user("eve")
        self.assertEqual((await self.store.load()).route.rules, foreign)

    async def test_retries_skip_backup_and_reload(self):
        await self.service.create_user("alice")
        self.socks.auth_users = {"alice"}
        await self.routes.set("vpn", self.socks)
        config = await self.store.load()
        config.outbounds[-1].bind_interface = "eth0"
        await self.store.save(config)
        self.runtime.reload = AsyncMock()
        with patch.object(self.store, "backup", wraps=self.store.backup) as backup:
            await self.routes.set("vpn", self.socks)
            await self.routes.add_users("vpn", {"alice"})
            await self.routes.remove_user("vpn", "absent")
            with self.assertRaises(UserNotFoundError):
                await self.service.delete_user("absent")
            backup.assert_not_awaited()
            self.runtime.reload.assert_not_awaited()
        self.assertEqual(await self.store.load(), config)

    async def test_concurrent_user_and_route_changes_share_one_lock(self):
        await self.service.create_user("alice")
        await self.routes.set("vpn", self.socks)
        await asyncio.gather(
            self.routes.add_user("vpn", "alice"), self.service.create_user("bob")
        )
        saved = await self.store.load()
        self.assertEqual(saved.usernames, {"alice", "bob"})
        self.assertEqual(saved.route.rules[0].auth_user, ["alice"])

    async def test_cancelled_write_finishes_before_rollback(self):
        started = threading.Event()
        release = threading.Event()
        replace = os.replace

        def delayed_replace(source, destination):
            started.set()
            self.assertTrue(release.wait(5))
            replace(source, destination)

        with (
            patch("os.replace", delayed_replace),
            patch.object(self.store, "restore", wraps=self.store.restore) as restore,
        ):
            request = asyncio.create_task(self.service.create_user("cancelled"))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 5))
                request.cancel()
                await asyncio.sleep(0)
                premature_restore = restore.await_count
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await request
            self.assertEqual(premature_restore, 0)
            restore.assert_awaited_once()
        self.assertNotIn("cancelled", (await self.store.load()).usernames)

    async def test_failed_reload_restores_previous_file(self):
        path = self.store.config_path
        before = await asyncio.to_thread(path.read_bytes) + b"\r\n"
        await asyncio.to_thread(path.write_bytes, before)
        for error in (SingBoxReloadError("injected"), asyncio.CancelledError()):
            self.runtime.reload = AsyncMock(side_effect=[error, None])
            with self.assertRaises(type(error)):
                await self.service.create_user("failed")
            self.assertEqual(await asyncio.to_thread(path.read_bytes), before)
            self.assertEqual(self.runtime.reload.await_count, 2)

    async def test_backups_with_identical_clock_preserve_both_snapshots(self):
        with patch("adapters.singbox_file_store.datetime") as clock:
            clock.now.return_value = datetime(2026, 11, 4, tzinfo=UTC)
            first = await self.store.backup()
            config = await self.store.load()
            config.log.level = "debug"
            await self.store.save(config)
            second = await self.store.backup()
        self.assertNotEqual(first, second)
        if os.name == "posix":
            for path, mode in ((self.store.backup_dir, 0o700), (Path(first), 0o600)):
                info = await asyncio.to_thread(path.stat)
                self.assertEqual(info.st_mode & 0o777, mode)
        first_data = await asyncio.to_thread(Path(first).read_text)
        second_data = await asyncio.to_thread(Path(second).read_text)
        self.assertEqual(json.loads(first_data)["log"]["level"], "info")
        self.assertEqual(json.loads(second_data)["log"]["level"], "debug")


class CompositionContract(unittest.TestCase):
    def test_auth_type_narrowing_preserves_missing_default_and_matching_cases(self):
        for configured, supplied, expected in (
            (None, None, False),
            ("change-me-in-production", "change-me-in-production", False),
            ("   ", "   ", False),
            ("synthetic-test-secret", "\xff", False),
            ("synthetic-test-secret", None, False),
            ("synthetic-test-secret", "", False),
            ("synthetic-test-secret", "other", False),
            ("synthetic-test-secret", "synthetic-test-secret", True),
        ):
            values = {"API_SECRET": configured} if configured is not None else {}
            with (
                self.subTest(configured=configured, supplied=supplied),
                patch.dict(os.environ, values, clear=True),
            ):
                self.assertIs(authentication.is_valid_api_secret(supplied), expected)

    def test_runtime_options_do_not_change_timeout_type(self):
        for tuic in (False, True):
            values = {
                "VPN_RUNTIME": "xray",
                "XRAY_CONFIG_PATH": "/not-present/xray.json",
            }
            if tuic:
                values.update(
                    TUIC_CONTAINER_NAME="companion",
                    TUIC_CONFIG_PATH="/not-present/tuic.json",
                    TUIC_STATS_LISTEN="127.0.0.1:10086",
                )
            with (
                self.subTest(tuic=tuic),
                patch.dict(os.environ, values, clear=True),
                patch.object(runtime, "container_runtime", None),
            ):
                instance = runtime.get_container_runtime()
                self.assertIs(type(instance.timeout), int)
                self.assertEqual(instance.timeout, 30)


if __name__ == "__main__":
    unittest.main()
