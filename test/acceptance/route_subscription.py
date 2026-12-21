"""Exercise the real subscription endpoint for a SOCKS-routed HY2 user."""

from __future__ import annotations

import base64
import json
import os
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path


def main() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services/node/src"))
    os.environ.update(
        DEV_MODE="true",
        LOG_LEVEL="INFO",
        HIDE_ENDPOINTS="false",
        API_SECRET="local-acceptance-secret",
        SUBSCRIPTION_ENABLED="true",
        PUBLISHED_PROTOCOLS="hysteria2",
        HYSTERIA2_PUBLIC_PORT="443",
    )

    import uvicorn
    from adapters.xray_config import render_xray_config

    with tempfile.TemporaryDirectory(prefix="feint-route-sub-") as directory:
        path = Path(directory) / "config.json"
        users = ["routed-user", "direct-user"]
        config = {
            "log": {"level": "warning"},
            "inbounds": [
                {
                    "type": "vless",
                    "tag": "vless-reality-in",
                    "listen": "127.0.0.1",
                    "listen_port": 38519,
                    "users": [
                        {"name": name, "uuid": "08bec104-27ca-4373-9388-a6dada8e94dd"}
                        for name in users
                    ],
                    "tls": {
                        "enabled": True,
                        "server_name": "example.com",
                        "reality": {
                            "handshake": {"server": "example.com", "server_port": 443},
                            "private_key": "local-acceptance-key",
                            "short_id": ["abcd"],
                        },
                    },
                },
                {
                    "type": "hysteria2",
                    "tag": "hysteria2-in",
                    "listen": "127.0.0.1",
                    "listen_port": 39092,
                    "tls": {
                        "enabled": True,
                        "certificate_path": "/tmp/local-acceptance.crt",
                        "key_path": "/tmp/local-acceptance.key",
                        "alpn": ["h3"],
                    },
                    "obfs": {"type": "salamander", "password": "test-obfs"},
                    "users": [
                        {"name": name, "password": "test-hy2-password"}
                        for name in users
                    ],
                },
            ],
            "outbounds": [
                {
                    "type": "socks",
                    "tag": "outbound:old-route",
                    "server": "127.0.0.1",
                    "server_port": 39083,
                }
            ],
            "route": {
                "rules": [
                    {
                        "auth_user": ["routed-user"],
                        "outbound": "outbound:old-route",
                        "port": [443, 8443],
                    }
                ],
                "final": "direct",
            },
        }
        path.write_text(json.dumps(config), encoding="utf-8")
        xray_path = Path(directory) / "xray.json"
        render_xray_config(str(path), str(xray_path))
        rule = json.loads(xray_path.read_bytes())["routing"]["rules"][0]
        assert rule["user"] == ["routed-user"] and rule["port"] == "443,8443"
        os.environ.update(
            CONFIG_PATH=str(path),
            BACKUP_DIR=str(path.parent / "backups"),
            TRAFFIC_STATE_PATH=str(path.parent / "traffic.json"),
        )
        from main import app

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, lifespan="off")
        )
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            client = urllib.request.build_opener(urllib.request.ProxyHandler({}))

            def request(
                method: str,
                route: str,
                body: dict | None = None,
                expected: int = 204,
                *,
                auth: bool = True,
            ) -> bytes:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}{route}",
                    data=json.dumps(body).encode() if body is not None else None,
                    headers={"Content-Type": "application/json"},
                    method=method,
                )
                if auth:
                    req.add_header("X-API-Secret", "local-acceptance-secret")
                try:
                    response = client.open(req)
                except urllib.error.HTTPError as error:
                    response = error
                with response:
                    assert response.status == expected
                    return response.read()

            for route in ("/users", "/status", "/sub/settings"):
                request("GET", route, expected=401, auth=False)
            assert (
                json.loads(request("GET", "/status", expected=200))["user_count"] == 2
            )
            request("GET", "/openapi.json", expected=404, auth=False)
            invalid = {"type": "socks", "password": "private-value"}
            assert b"private-value" not in request(
                "PUT", "/outbound/test", invalid, 422
            )

            socks = {"type": "socks", "server": "127.0.0.1", "server_port": 39084}
            request("PUT", "/outbound/new-route", socks)
            for _ in range(2):
                request("POST", "/outbound/new-route/users", {"users": ["routed-user"]})
            typo = socks | {"auth_user": ["routed-user"]}
            request("PUT", "/outbound/new-route", typo, 422)
            request("DELETE", "/outbound/new-route", expected=409)
            persisted = json.loads(path.read_text(encoding="utf-8"))
            assignments = [
                rule["outbound"]
                for rule in persisted["route"]["rules"]
                if "routed-user" in rule.get("auth_user", [])
            ]
            assert assignments == ["outbound:new-route"], assignments
            backups = sorted((Path(directory) / "backups").glob("config_*.json"))
            assert len(backups) == 2, backups
            assert sorted(
                len(json.loads(backup.read_text(encoding="utf-8"))["outbounds"])
                for backup in backups
            ) == [1, 2]
            render_xray_config(str(path), str(xray_path))
            xray = json.loads(xray_path.read_text(encoding="utf-8"))
            xray_assignments = [
                rule["outboundTag"]
                for rule in xray["routing"]["rules"]
                if "routed-user" in rule.get("user", [])
            ]
            assert xray_assignments == ["outbound:new-route"], xray_assignments
            request("POST", "/users", {"users": [{"username": "new-user"}]}, 200)
            persisted = json.loads(path.read_text(encoding="utf-8"))
            hy2 = next(
                item for item in persisted["inbounds"] if item["type"] == "hysteria2"
            )
            assert hy2["obfs"] == {"type": "salamander", "password": "test-obfs"}
            assert hy2["tls"]["alpn"] == ["h3"]
            before = sorted((Path(directory) / "backups").glob("config_*.json"))
            request("POST", "/users", {"users": [{"username": "new-user"}]}, 200)
            assert sorted((Path(directory) / "backups").glob("config_*.json")) == before
            for name in users:
                payload = request(
                    "GET",
                    f"/sub/{name}?server_domain=ru.example",
                    expected=200,
                    auth=False,
                )
                links = base64.b64decode(payload).decode().splitlines()
                assert len(links) == 1, links
                assert links[0].startswith("hysteria2://"), links
                assert "@ru.example:443" in links[0], links
            request(
                "GET",
                "/sub/missing-user?server_domain=ru.example",
                expected=404,
                auth=False,
            )
            request("DELETE", "/user/direct-user", {}, 200)
        finally:
            server.should_exit = True
            thread.join(timeout=5)

        previous = xray_path.read_bytes()
        config["route"]["rules"][0]["domain_suffix"] = [".example"]
        path.write_text(json.dumps(config), encoding="utf-8")
        try:
            render_xray_config(str(path), str(xray_path))
        except ValueError:
            assert xray_path.read_bytes() == previous
        else:
            raise AssertionError("Unsupported route condition was silently dropped")


if __name__ == "__main__":
    with redirect_stdout(StringIO()) as logs, redirect_stderr(logs):
        main()
    output = logs.getvalue()
    for private in ("routed-user", "direct-user", "missing-user", "ru.example"):
        assert private not in output, "Subscription data leaked into logs"
    assert "/sub/{username}" in output
    print("Route reassignment, HY2 subscriptions and request logging passed")
