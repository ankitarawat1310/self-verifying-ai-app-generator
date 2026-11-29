"""Isolated live preview of a finished app (plan: isolated live preview service).

The verified bundle is unpacked into its own folder and started with docker compose plus an override that:
- puts the database and backend on an internal network with no outbound access,
- publishes only the frontend, on one free port bound to SVAGA_PREVIEW_BIND (default 127.0.0.1),
- caps CPU and memory per service and throws the database away on stop,
- stops the whole app after SVAGA_PREVIEW_MINUTES.

Previews run the exact verified bundle, never code from a failed or unfinished run.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import threading
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

OVERRIDE = """# Written by the SVAGA preview service, not part of the bundle.
services:
  db:
    networks: [internal]
    volumes: !reset []
    mem_limit: 512m
    cpus: 0.5
  backend:
    networks: [internal]
    mem_limit: 512m
    cpus: 1.0
    read_only: true
    tmpfs: [/tmp]
  frontend:
    networks: [internal, edge]
    ports: !override
      - "{bind}:{port}:8080"
    mem_limit: 256m
    cpus: 0.5

networks:
  internal:
    internal: true
  edge: {{}}
"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def unpack(bundle: Path, target: Path) -> Path:
    """Unzip safely (no absolute paths or ..) and return the app folder inside."""
    target.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(bundle) as z:
        for name in z.namelist():
            parts = Path(name).parts
            if name.startswith("/") or ".." in parts:
                raise ValueError(f"unsafe path in bundle: {name}")
        z.extractall(target)
    folders = [p for p in target.iterdir() if p.is_dir()]
    if len(folders) != 1:
        raise ValueError("bundle should contain exactly one app folder")
    return folders[0]


@dataclass
class Preview:
    run_id: str
    project: str
    app_dir: Path
    port: int
    url: str
    started_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    status: str = "starting"  # starting | running | failed | stopped
    error: str | None = None


class PreviewManager:
    def __init__(self, root: Path, *, minutes: int = 20, host: str = "localhost", bind: str | None = None,
                 docker: str = "docker", runner=subprocess.run, max_previews: int = 3):
        self.root = Path(root)
        self.minutes = minutes
        self.host = host
        self.bind = bind or os.environ.get("SVAGA_PREVIEW_BIND", "127.0.0.1")
        self.docker = docker
        self.runner = runner
        self.max_previews = max_previews
        self.previews: dict[str, Preview] = {}
        self._lock = threading.Lock()

    def _compose(self, p: Preview, *args: str, timeout: int = 900):
        cmd = [self.docker, "compose", "-p", p.project, "-f", "docker-compose.yml", "-f", "compose.preview.yml", *args]
        return self.runner(cmd, cwd=p.app_dir, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout)

    def start(self, run_id: str, bundle: Path) -> Preview:
        with self._lock:
            self.reap()
            existing = self.previews.get(run_id)
            if existing and existing.status in ("starting", "running"):
                return existing
            if sum(p.status in ("starting", "running") for p in self.previews.values()) >= self.max_previews:
                raise RuntimeError(f"{self.max_previews} previews are already running; stop one first")
            folder = self.root / run_id[:8]
            shutil.rmtree(folder, ignore_errors=True)
            app_dir = unpack(bundle, folder)
            port = free_port()
            (app_dir / "compose.preview.yml").write_text(OVERRIDE.format(bind=self.bind, port=port), encoding="utf-8")
            p = Preview(run_id=run_id, project=f"svaga-preview-{run_id[:8]}", app_dir=app_dir, port=port,
                        url=f"http://{self.host}:{port}/", expires_at=time.time() + self.minutes * 60)
            self.previews[run_id] = p
        threading.Thread(target=self._up, args=(p,), daemon=True).start()
        return p

    def _up(self, p: Preview) -> None:
        try:
            r = self._compose(p, "up", "-d", "--build", "--wait")
            if r.returncode == 0:
                p.status = "running"
                p.expires_at = time.time() + self.minutes * 60
                timer = threading.Timer(self.minutes * 60, self._expire, args=(p,))
                timer.daemon = True
                timer.start()
            else:
                p.status, p.error = "failed", ((r.stderr or "") + (r.stdout or ""))[-1500:]
                self._compose(p, "down", "-v", "--remove-orphans", timeout=180)
        except Exception as e:  # docker missing, timeout
            p.status, p.error = "failed", f"{type(e).__name__}: {e}"

    def _expire(self, p: Preview) -> None:
        # Expire even when the user closes the platform tab. An older timer must
        # never stop a newer preview for the same run.
        if self.previews.get(p.run_id) is p and p.status == "running":
            self.stop(p.run_id)

    def get(self, run_id: str) -> Preview | None:
        self.reap()
        return self.previews.get(run_id)

    def stop(self, run_id: str) -> Preview | None:
        p = self.previews.get(run_id)
        if p and p.status in ("starting", "running", "failed"):
            try:
                self._compose(p, "down", "-v", "--remove-orphans", timeout=180)
            finally:
                p.status = "stopped"
        return p

    def reap(self) -> None:
        now = time.time()
        for p in list(self.previews.values()):
            if p.status in ("starting", "running") and now > p.expires_at:
                self.stop(p.run_id)

    def stop_all(self) -> None:
        for run_id in list(self.previews):
            self.stop(run_id)
