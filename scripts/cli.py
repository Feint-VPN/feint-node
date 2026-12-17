"""Run node diagnostics or Compose from the installation directory."""

import subprocess
import sys
from pathlib import Path

if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    args = sys.argv[2:]
    if sys.argv[1:2] == ["diagnose"]:
        sys.exit(subprocess.call(["bash", root / "scripts/diagnose.sh", *args]))
    if sys.argv[1:2] != ["compose"]:
        sys.exit("Usage: cli.py {compose [--dev] | diagnose} ...")

    file = "deploy/docker-compose.yml"
    if args[:1] == ["--dev"]:
        file = "deploy/docker-compose.dev.yml"
        args = args[1:]

    compose = ["docker", "compose", "--project-directory=.", "--env-file=.env.local"]
    sys.exit(subprocess.call([*compose, "-f", file, *args], cwd=root))
