"""Adapter: read/write sing-box config.json atomically."""

import asyncio
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from domain.models import SingBoxConfig
from domain.ports import IConfigStore


class SingBoxFileStore(IConfigStore):
    def __init__(
        self,
        config_path: str = "/opt/sing-box/config.json",
        backup_dir: str = "/opt/sing-box/backups",
    ) -> None:
        self.config_path = Path(config_path)
        self.backup_dir = Path(backup_dir)

    async def load(self) -> SingBoxConfig:
        return await asyncio.to_thread(self._load)

    def _load(self) -> SingBoxConfig:
        return SingBoxConfig.model_validate_json(self.config_path.read_bytes())

    async def save(self, config: SingBoxConfig) -> None:
        # A cancelled to_thread call can still replace the file after rollback.
        write = asyncio.create_task(asyncio.to_thread(self._replace, config))
        try:
            await asyncio.shield(write)
        except asyncio.CancelledError:
            await write
            raise

    async def backup(self) -> str:
        return await asyncio.to_thread(self._backup)

    def _backup(self) -> str:
        self.backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        ts = datetime.now(tz=UTC).strftime("%Y%m%d_%H%M%S")
        return self._write(
            self.backup_dir, f"config_{ts}_", self.config_path.read_bytes()
        )

    async def restore(self, backup_path: str) -> None:
        await asyncio.to_thread(self._replace, Path(backup_path))

    def _replace(self, source: SingBoxConfig | Path) -> None:
        """Atomically publish a new configuration or the exact backup bytes."""
        data = (
            source.read_bytes()
            if isinstance(source, Path)
            else source.model_dump_json(exclude_none=True, indent=2).encode()
        )
        pending = self._write(self.config_path.parent, ".cfg_", data)
        try:
            os.replace(pending, self.config_path)
        except OSError:
            os.unlink(pending)
            raise

    @staticmethod
    def _write(directory: Path, prefix: str, data: bytes) -> str:
        """Write and flush a unique private file before exposing its path."""
        fd, path = tempfile.mkstemp(dir=directory, prefix=prefix, suffix=".json")
        try:
            with os.fdopen(fd, "wb") as file:
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
        except Exception:
            os.unlink(path)
            raise
        return path
