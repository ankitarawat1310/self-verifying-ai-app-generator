"""Fresh-machine bundle test (plan: a downloaded bundle starts on a clean machine with the documented commands).

Needs only Python 3.10+ and Docker. Steps:
1. Unzip into a new temporary folder.
2. Recompute every file's sha256 and the build hash; both must match manifest.json and verification_report.json.
3. docker compose up --build --wait (the README's command), then check the home page and /api/health.
4. Run the bundled tests with the bundled gate override.
5. Tear everything down, volumes included.

    python sandbox/verify_bundle.py svaga-1a2b3c4d.zip [--keep]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

SKIP = {"manifest.json", "verification_report.json"}


def check_hashes(app: Path) -> list[str]:
    """Problems found comparing the files on disk with the manifest (empty list = all good)."""
    manifest = json.loads((app / "manifest.json").read_text(encoding="utf-8"))
    report = json.loads((app / "verification_report.json").read_text(encoding="utf-8"))
    problems = []
    listed = {f["path"]: f["sha256"] for f in manifest["files"]}
    on_disk = {p.relative_to(app).as_posix() for p in app.rglob("*") if p.is_file()} - SKIP
    for path in sorted(on_disk - set(listed)):
        problems.append(f"file not in the manifest: {path}")
    for path, sha in listed.items():
        f = app / path
        if not f.is_file():
            problems.append(f"missing file: {path}")
        elif hashlib.sha256(f.read_bytes()).hexdigest() != sha:
            problems.append(f"changed file: {path}")
    joined = "\n".join(f"{p}:{listed[p]}" for p in sorted(listed))
    build = hashlib.sha256(joined.encode()).hexdigest()
    if build != manifest["build_hash"]:
        problems.append("build hash does not match the manifest")
    if report.get("build_hash") != manifest["build_hash"]:
        problems.append("verification report is for a different build")
    if not report.get("passed"):
        problems.append("verification report says the gate did not pass")
    return problems


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _get(url: str, timeout: float = 60) -> int:
    deadline = time.time() + timeout
    while True:
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                return r.status
        except Exception:
            if time.time() > deadline:
                return 0
            time.sleep(1)


def run(cmd: list[str], cwd: Path, env: dict | None = None, timeout: int = 1800) -> subprocess.CompletedProcess:
    import os

    print("$", " ".join(cmd), flush=True)
    return subprocess.run(cmd, cwd=cwd, env={**os.environ, **(env or {})}, timeout=timeout, text=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("bundle", type=Path)
    ap.add_argument("--keep", action="store_true", help="leave the app running and the folder in place")
    args = ap.parse_args()

    work = Path(tempfile.mkdtemp(prefix="svaga-verify-"))
    with zipfile.ZipFile(args.bundle) as z:
        if any(n.startswith("/") or ".." in Path(n).parts for n in z.namelist()):
            print("FAIL: unsafe paths in the zip")
            return 1
        z.extractall(work)
    apps = [p for p in work.iterdir() if p.is_dir()]
    app = apps[0]
    results = {}

    problems = check_hashes(app)
    results["hashes"] = not problems
    for p in problems:
        print("  -", p)

    port = _free_port()
    env = {"APP_PORT": str(port), "DB_PASSWORD": "verify-" + hashlib.sha256(str(time.time()).encode()).hexdigest()[:12]}
    project = ["-p", f"svaga-verify-{port}"]
    try:
        up = run(["docker", "compose", *project, "up", "-d", "--build", "--wait"], app, env)
        results["compose_up"] = up.returncode == 0
        results["home_page"] = _get(f"http://localhost:{port}/") == 200
        results["api_health"] = _get(f"http://localhost:{port}/api/health") == 200
        gate = ["docker", "compose", *project, "-f", "docker-compose.yml", "-f", "compose.gate.yml", "--profile", "gate"]
        run([*gate, "down", "-v"], app, env)
        run([*gate, "up", "-d", "--build", "--wait", "db", "backend", "frontend"], app, env)
        tests = run([*gate, "run", "--rm", "tests", "pytest", "-q"], app, env)
        results["bundled_tests"] = tests.returncode == 0
    finally:
        if not args.keep:
            run(["docker", "compose", *project, "-f", "docker-compose.yml", "-f", "compose.gate.yml", "--profile",
                 "gate", "down", "-v", "--remove-orphans"], app, env)
    print("\nFresh-machine bundle test:", app.name)
    for k, v in results.items():
        print(f"  {'PASS' if v else 'FAIL'}  {k}")
    ok = all(results.values())
    print("RESULT:", "PASS" if ok else "FAIL", f"(folder: {work})" if args.keep else "")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
