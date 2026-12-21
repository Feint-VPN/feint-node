"""Resolve the operator CLI's Compose models without starting containers."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class ComposeContract(unittest.TestCase):
    def test_installation_paths_and_secret_scope(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / "installation"
            (root / "scripts").mkdir(parents=True)
            cli = root / "scripts/cli.py"
            shutil.copyfile(ROOT / "scripts/cli.py", cli)
            shutil.copytree(ROOT / "deploy", root / "deploy")
            shutil.copyfile(ROOT / ".env.example", root / ".env.local")
            env = {
                key: value
                for key, value in os.environ.items()
                if key != "API_SECRET" and not key.startswith("COMPOSE_")
            }

            def resolve(*args: str) -> dict:
                command = [sys.executable, cli, "compose", *args]
                output = subprocess.check_output(
                    [*command, "config", "--format", "json"],
                    cwd=directory,
                    env=env,
                    timeout=30,
                )
                return json.loads(output)

            base = resolve()
            self.assertEqual(
                base["volumes"]["sing-box-data"]["name"], "installation_sing-box-data"
            )
            services = base["services"]
            readers = {
                name
                for name, service in services.items()
                if service.get("environment", {}).get("API_SECRET")
            }
            self.assertEqual(readers, {"vpn-node-api"})
            mounts = services["vpn-node-api"]["volumes"]
            binds = {item["target"]: item["source"] for item in mounts}
            self.assertEqual(
                Path(binds["/opt/vpn-node/.env.local"]), root / ".env.local"
            )
            dev = resolve("--dev")["services"]
            for name, service in (("vpn-node-api", "node"), ("rathole", "rathole")):
                self.assertEqual(
                    Path(dev[name]["build"]["context"]), root / "services" / service
                )


if __name__ == "__main__":
    unittest.main()
