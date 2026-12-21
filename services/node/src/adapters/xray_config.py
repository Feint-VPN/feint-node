"""Render the canonical Feint VLESS config for Xray-core."""

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from adapters.xray_socks import socks_outbound
from domain.constants import OUTBOUND_PREFIX
from domain.models import Inbound, SingBoxConfig


def _hysteria_inbound(inbound: Inbound, *, tag: str, port: int) -> dict[str, Any]:
    tls = inbound.tls
    if tls is None or not tls.certificate_path or not tls.key_path:
        raise ValueError("Xray Hysteria2 TLS settings are incomplete")
    return {
        "tag": tag,
        "listen": "0.0.0.0",
        "port": port,
        "protocol": "hysteria",
        "settings": {
            "version": 2,
            "clients": [
                {"auth": user.password, "email": user.name, "level": 0}
                for user in inbound.users
            ],
        },
        "streamSettings": {
            "network": "hysteria",
            "security": "tls",
            "tlsSettings": {
                "alpn": ["h3"],
                "certificates": [
                    {
                        "certificateFile": tls.certificate_path,
                        "keyFile": tls.key_path,
                    }
                ],
            },
            "hysteriaSettings": {"version": 2},
        },
    }


def build_xray_config(
    config: SingBoxConfig,
    api_listen: str = "0.0.0.0:10085",
    *,
    min_client_version: str = "",
    hysteria2_compat_port: int | None = None,
    control_api: bool = False,
) -> dict[str, Any]:
    inbound = next(
        (item for item in config.inbounds if item.tag == "vless-reality-in"), None
    )
    if inbound is None or inbound.tls is None or inbound.tls.reality is None:
        raise ValueError("Xray runtime requires a VLESS REALITY inbound")
    managed_outbounds = [
        item for item in config.outbounds if item.tag.startswith(OUTBOUND_PREFIX)
    ]
    unsupported = [item.type for item in managed_outbounds if item.type != "socks"]
    if unsupported:
        raise ValueError(
            f"Xray runtime does not support managed outbound: {unsupported[0]}"
        )

    reality = inbound.tls.reality
    handshake = reality.get("handshake") or {}
    server_name = inbound.tls.server_name or handshake.get("server")
    private_key = reality.get("private_key")
    short_ids = reality.get("short_id")
    if not server_name or not private_key or not short_ids:
        raise ValueError("VLESS REALITY settings are incomplete")

    hysteria = next(
        (item for item in config.inbounds if item.tag == "hysteria2-in"), None
    )
    inbounds: list[dict[str, Any]] = [
        {
            "tag": inbound.tag,
            "listen": "0.0.0.0",
            "port": inbound.listen_port,
            "protocol": "vless",
            "settings": {
                "clients": [
                    {
                        "id": user.uuid,
                        "email": user.name,
                        "flow": user.flow or "xtls-rprx-vision",
                        "level": 0,
                    }
                    for user in inbound.users
                ],
                "decryption": "none",
            },
            "streamSettings": {
                "network": "tcp",
                "security": "reality",
                "realitySettings": {
                    "target": f"{handshake.get('server', server_name)}:{handshake.get('server_port', 443)}",
                    "serverNames": [server_name],
                    "privateKey": private_key,
                    "shortIds": short_ids,
                },
            },
        }
    ]
    min_client_version = min_client_version.strip()
    if min_client_version:
        inbounds[0]["streamSettings"]["realitySettings"]["minClientVer"] = (
            min_client_version
        )
    if hysteria is not None:
        inbounds.append(
            _hysteria_inbound(
                hysteria,
                tag=hysteria.tag,
                port=hysteria.listen_port,
            )
        )
        if hysteria2_compat_port is not None:
            compat_port = hysteria2_compat_port
            if not 1 <= compat_port <= 65535:
                raise ValueError("HYSTERIA2_COMPAT_PORT must be between 1 and 65535")
            if compat_port != hysteria.listen_port:
                inbounds.append(
                    _hysteria_inbound(
                        hysteria,
                        tag=f"{hysteria.tag}-compat",
                        port=compat_port,
                    )
                )

    reverse_exit = next(
        (item for item in config.inbounds if item.tag == "reverse-exit-in"), None
    )
    if reverse_exit is not None:
        inbounds.append(
            {
                "tag": reverse_exit.tag,
                "listen": "127.0.0.1",
                "port": reverse_exit.listen_port,
                "protocol": "socks",
                "settings": {"auth": "noauth", "udp": False},
            }
        )

    xray_outbounds: list[dict[str, Any]] = [
        {"protocol": "freedom", "tag": "direct"},
        {"protocol": "blackhole", "tag": "block"},
    ]
    tags = {}
    for outbound in managed_outbounds:
        rendered = socks_outbound(outbound.tag, outbound.model_dump())
        xray_outbounds.append(rendered)
        tags[outbound.tag] = rendered["tag"]

    managed_rules = []
    for rule in config.route.rules:
        if not rule.outbound or not rule.outbound.startswith(OUTBOUND_PREFIX):
            continue
        # Dropping an unsupported condition would route more traffic than intended.
        if rule.action not in (None, "route") or rule.model_fields_set - {
            "action",
            "auth_user",
            "outbound",
            "port",
        }:
            raise ValueError("Unsupported Xray route condition")
        route: dict[str, Any] = {"type": "field", "outboundTag": tags[rule.outbound]}
        if rule.auth_user:
            route["user"] = rule.auth_user
        if rule.port:
            route["port"] = ",".join(map(str, rule.port))
        if not rule.auth_user and not rule.port:
            raise ValueError("Xray route requires users or ports")
        managed_rules.append(route)

    xray = {
        "log": {"loglevel": config.log.level},
        "api": {
            "tag": "api",
            "listen": api_listen,
            "services": ["StatsService", "HandlerService", "RoutingService"]
            if control_api
            else ["StatsService"],
        },
        "policy": {
            "levels": {
                "0": {
                    "statsUserUplink": True,
                    "statsUserDownlink": True,
                }
            }
        },
        "stats": {},
        "inbounds": inbounds,
        "outbounds": xray_outbounds,
        "routing": {
            "domainStrategy": "IPIfNonMatch",
            "rules": [
                *managed_rules,
                {
                    "type": "field",
                    "ip": ["geoip:private", "geoip:ru"],
                    "outboundTag": "block",
                },
            ],
        },
    }

    return xray


def render_xray_config(
    source: str,
    destination: str,
    api_listen: str = "0.0.0.0:10085",
    *,
    min_client_version: str = "",
    hysteria2_compat_port: int | None = None,
    control_api: bool = False,
) -> None:
    config = SingBoxConfig.model_validate_json(Path(source).read_text(encoding="utf-8"))
    xray = build_xray_config(
        config,
        api_listen,
        min_client_version=min_client_version,
        hysteria2_compat_port=hysteria2_compat_port,
        control_api=control_api,
    )
    path = Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".xray_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(xray, file, indent=2, ensure_ascii=False)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
        os.chmod(path, 0o600)
    except Exception:
        Path(temporary).unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    import sys

    render_xray_config(
        sys.argv[1],
        sys.argv[2],
        sys.argv[3]
        if len(sys.argv) > 3
        else os.getenv("XRAY_API_LISTEN", "0.0.0.0:10085"),
        min_client_version=os.getenv("XRAY_REALITY_MIN_CLIENT_VERSION", ""),
        hysteria2_compat_port=int(os.environ["HYSTERIA2_COMPAT_PORT"])
        if os.getenv("HYSTERIA2_COMPAT_PORT")
        else None,
        control_api=os.getenv("XRAY_HOT_RELOAD", "false").lower() == "true",
    )
