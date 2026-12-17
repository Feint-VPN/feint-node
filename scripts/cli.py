"""Run the node's Compose project from its installation directory."""

import subprocess
import sys
from pathlib import Path

if __name__ == "__main__":
    if sys.argv[1:2] != ["compose"]:
        sys.exit("Usage: cli.py compose [--dev] COMMAND ...")

    args = sys.argv[2:]
    file = "deploy/docker-compose.yml"
    if args[:1] == ["--dev"]:
        file = "deploy/docker-compose.dev.yml"
        args = args[1:]

    root = Path(__file__).resolve().parents[1]
    compose = ["docker", "compose", "--project-directory=.", "--env-file=.env.local"]
    sys.exit(subprocess.call([*compose, "-f", file, *args], cwd=root))
