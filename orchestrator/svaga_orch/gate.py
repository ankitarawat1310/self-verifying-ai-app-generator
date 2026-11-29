"""The Tier 1 verification gate: build, migrate, API tests, browser smoke test.

Two runners produce the same GateResult:
- DockerGateRunner (default on the team machines): docker compose with compose.gate.yml, so every
  service runs on an internal network with no outbound access and nothing published to the host.
- LocalGateRunner (development and CI without Docker): a throwaway Postgres database, uvicorn,
  vite preview and pytest in local processes. Same checks, weaker isolation: use it only for
  code you trust (tests, fixtures), never for real generated code from an untrusted request.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from svaga_contracts import GateCheck

NPM = shutil.which("npm") or "npm"  # npm.cmd on Windows
NPX = shutil.which("npx") or "npx"

CHECK_ORDER = ("backend_build", "frontend_build", "migrate", "contract", "api_tests", "ui_smoke")
# (check, test file). `contract` is the conformance test SVAGA generates from the contract; the others are the
# Test writer's. A check whose file is missing (an app built before the check existed) is skipped.
TEST_CHECKS = (("contract", "test_contract.py"), ("api_tests", "test_api.py"), ("ui_smoke", "test_ui_smoke.py"))


@dataclass
class GateFailure:
    nodeid: str
    message: str


@dataclass
class GateResult:
    checks: list[GateCheck] = field(default_factory=list)
    failures: list[GateFailure] = field(default_factory=list)
    logs: dict[str, str] = field(default_factory=dict)
    infra_error: str | None = None
    flaky: list[str] = field(default_factory=list)  # failed, then passed when re-run once

    @property
    def passed(self) -> bool:
        return self.infra_error is None and bool(self.checks) and all(c.passed for c in self.checks)

    @property
    def first_failed(self) -> GateCheck | None:
        return next((c for c in self.checks if not c.passed), None)

    def summary(self) -> dict:
        return {
            "passed": self.passed,
            "checks": [c.model_dump() for c in self.checks],
            "failures": [f.__dict__ for f in self.failures][:20],
            "infra_error": self.infra_error,
            "flaky": self.flaky,
        }


def _tail(text: str, n: int = 6000) -> str:
    return text[-n:]


def _run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    """Run a command and capture text as UTF-8.

    Docker and npm print UTF-8. On Windows, text=True alone decodes with the
    console code page (cp1252), the reader thread dies, and stdout comes back None.
    """
    kwargs.setdefault("capture_output", True)
    kwargs.setdefault("text", True)
    kwargs.setdefault("encoding", "utf-8")
    kwargs.setdefault("errors", "replace")
    return subprocess.run(cmd, **kwargs)


def _text(proc: subprocess.CompletedProcess) -> str:
    return (proc.stdout or "") + (proc.stderr or "")


_ERROR_LINE = re.compile(r"\berror\b|ERR!|Traceback|Exception|SyntaxError", re.IGNORECASE)


def error_summary(log: str, n: int = 1500) -> str:
    """The lines that say what went wrong (e.g. `src/App.tsx(55,33): error TS2304 ...`), not the build preamble."""
    lines = [line for line in log.splitlines() if _ERROR_LINE.search(line)]
    return "\n".join(lines[-12:])[-n:] if lines else _tail(log, n)


def browser_state(results: Path) -> str:
    """What the browser saw when UI tests failed (written by the template's conftest)."""
    parts = []
    for f in sorted(Path(results).glob("ui-failure-*.json")):
        try:
            parts.append(f.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
    return "\n".join(parts)


def clear_stale_results(results: Path) -> None:
    for f in Path(results).glob("ui-failure-*.json"):
        try:
            f.unlink()
        except OSError:
            pass


def _case_nodeid(case) -> str:
    classname = case.get("classname", "")
    name = case.get("name", "")
    if not classname:
        # Pytest collection errors describe a module, not a runnable test.
        return name if name.endswith(".py") else name + ".py"
    return f"{classname.replace('.', '/')}.py::{name}"


def parse_junit(path: Path) -> tuple[int, int, list[GateFailure]]:
    """(tests, failed, failures) from a pytest junit xml file."""
    if not path.exists():
        return 0, 0, []
    root = ET.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    total = failed = 0
    failures: list[GateFailure] = []
    for s in suites:
        for case in s.iter("testcase"):
            total += 1
            bad = case.find("failure")
            if bad is None:
                bad = case.find("error")
            if bad is not None:
                failed += 1
                nodeid = _case_nodeid(case)
                msg = (bad.get("message") or "") + "\n" + (bad.text or "")
                failures.append(GateFailure(nodeid=nodeid, message=msg.strip()[:3000]))
    return total, failed, failures


def run_test_checks(res: GateResult, tests_dir: Path, results_dir: Path, pytest_fn, on_fail) -> None:
    """Run the test checks in order and stop at the first failure.

    pytest_fn(args, junit_path) runs pytest in the right place and returns the CompletedProcess. A failing
    check's failed tests are re-run once: those that pass the second time are recorded as flaky, which
    triage treats as its own class (never sent to repair as an app defect).
    """
    for check, test_file in TEST_CHECKS:
        if not (Path(tests_dir) / test_file).exists():
            continue
        junit = Path(results_dir) / f"{check}.xml"
        r = pytest_fn([test_file], junit)
        total, failed, failures = parse_junit(junit)
        res.logs[check] = _tail(_text(r))
        ok = r.returncode == 0 and total > 0
        detail = f"{total - failed}/{total} passed" if total else "no tests ran: " + _tail(_text(r), 1000)
        runnable = [f.nodeid for f in failures if "::" in f.nodeid
                    and "collection failure" not in f.message.lower()]
        if not ok and runnable:
            rerun_junit = Path(results_dir) / f"{check}-rerun.xml"
            rerun_junit.unlink(missing_ok=True)
            rerun = pytest_fn(runnable, rerun_junit)
            res.logs[check + "_rerun"] = f"exit code: {rerun.returncode}\n" + _tail(_text(rerun))
            # Absence of a failure is not evidence of a pass: selection errors,
            # empty reports and skipped tests must never become flaky successes.
            if rerun.returncode in (0, 1) and rerun_junit.exists():
                try:
                    cases = list(ET.parse(rerun_junit).getroot().iter("testcase"))
                    passed = {_case_nodeid(c) for c in cases
                              if all(c.find(tag) is None for tag in ("failure", "error", "skipped"))}
                    unsuccessful = {_case_nodeid(c) for c in cases
                                    if any(c.find(tag) is not None for tag in ("failure", "error", "skipped"))}
                    res.flaky += [nid for nid in runnable if nid in passed - unsuccessful]
                except ET.ParseError:
                    res.logs[check + "_rerun"] += "\nInvalid JUnit XML; no rerun passes confirmed."
        res.checks.append(GateCheck(name=check, passed=ok, detail=detail))
        res.failures += failures
        if not ok:
            on_fail(check)
            return


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_http(url: str, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(url, timeout=2).status_code < 500:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    return False


class LocalGateRunner:
    """Runs the gate with local processes. Needs: a Postgres server URL you can create databases on
    (SVAGA_GATE_PG_ADMIN_URL), Node 20+, and this Python environment (fastapi, uvicorn, psycopg,
    pytest, playwright). PW_CHROMIUM_PATH can point at an installed Chrome."""

    def __init__(self, pg_admin_url: str | None = None, cache_dir: Path | None = None):
        self.pg_admin_url = pg_admin_url or os.environ.get("SVAGA_GATE_PG_ADMIN_URL")
        self.cache_dir = Path(cache_dir or os.environ.get("SVAGA_CACHE_DIR", Path.home() / ".cache" / "svaga"))

    # Node modules are cached by lockfile hash so each run does not reinstall them.
    def _node_modules(self, frontend: Path) -> tuple[bool, str]:
        lock = (frontend / "package-lock.json").read_bytes()
        key = hashlib.sha256(lock).hexdigest()[:16]
        cached = self.cache_dir / f"npm-{key}" / "node_modules"  # must be named node_modules for resolution
        if not cached.exists():
            tmp = self.cache_dir / f"npm-{uuid.uuid4().hex[:6]}"
            tmp.mkdir(parents=True)
            shutil.copy(frontend / "package.json", tmp)
            shutil.copy(frontend / "package-lock.json", tmp)
            r = _run([NPM, "ci", "--no-audit", "--no-fund"], cwd=tmp)
            if r.returncode != 0:
                return False, _text(r)
            cached.parent.mkdir(parents=True, exist_ok=True)
            (tmp / "node_modules").rename(cached)
            shutil.rmtree(tmp, ignore_errors=True)
        target = frontend / "node_modules"
        if not target.exists():
            try:
                target.symlink_to(cached, target_is_directory=True)
            except OSError:  # Windows without symlink rights
                shutil.copytree(cached, target, symlinks=True)
        return True, ""

    def run(self, app_dir: Path) -> GateResult:
        import psycopg

        res = GateResult()
        app_dir = Path(app_dir)
        if not self.pg_admin_url:
            res.infra_error = "SVAGA_GATE_PG_ADMIN_URL is not set"
            return res
        procs: list[subprocess.Popen] = []
        dbname = f"gate_{uuid.uuid4().hex[:10]}"
        try:
            # backend_build: compile every backend module and import the app.
            r = _run(
                [sys.executable, "-c", "import compileall,sys; sys.exit(0 if compileall.compile_dir('app', quiet=1) else 1)"],
                cwd=app_dir / "backend",
            )
            ok = r.returncode == 0
            res.logs["backend_build"] = _tail(_text(r))
            res.checks.append(GateCheck(name="backend_build", passed=ok, detail="" if ok else error_summary(_text(r))))
            if not ok:
                return res

            # frontend_build: npm ci (cached), tsc --noEmit, vite build.
            fe = app_dir / "frontend"
            ok, log = self._node_modules(fe)
            if ok:
                r = _run([NPM, "run", "build"], cwd=fe)
                ok, log = r.returncode == 0, _text(r)
            res.logs["frontend_build"] = _tail(log)
            res.checks.append(GateCheck(name="frontend_build", passed=ok, detail="" if ok else error_summary(log)))
            if not ok:
                return res

            # migrate: fresh database, start the backend (it applies migrations on startup), wait for health.
            with psycopg.connect(self.pg_admin_url, autocommit=True) as conn:
                conn.execute(f"CREATE DATABASE {dbname}")
            base = self.pg_admin_url.rsplit("/", 1)[0]
            api_port, web_port = _free_port(), _free_port()
            env = {**os.environ, "DATABASE_URL": f"{base}/{dbname}"}
            be_log = app_dir / ".gate-results" / "backend.log"
            be_log.parent.mkdir(exist_ok=True)
            be = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(api_port)],
                cwd=app_dir / "backend", env=env, stdout=be_log.open("w"), stderr=subprocess.STDOUT,
            )
            procs.append(be)
            ok = _wait_http(f"http://127.0.0.1:{api_port}/api/health", 40) and be.poll() is None
            res.logs["migrate"] = _tail(be_log.read_text(errors="replace"))
            if not ok:
                res.logs["backend"] = res.logs["migrate"]
            res.checks.append(GateCheck(name="migrate", passed=ok, detail="" if ok else error_summary(be_log.read_text(errors="replace"))))
            if not ok:
                return res

            fe_env = {**os.environ, "BACKEND_URL": f"http://127.0.0.1:{api_port}"}
            fe_log = app_dir / ".gate-results" / "frontend.log"
            web = subprocess.Popen(
                [NPX, "vite", "preview", "--host", "127.0.0.1", "--port", str(web_port), "--strictPort"],
                cwd=fe, env=fe_env, stdout=fe_log.open("w"), stderr=subprocess.STDOUT,
            )
            procs.append(web)
            if not _wait_http(f"http://127.0.0.1:{web_port}/", 30):
                res.infra_error = "vite preview did not start: " + _tail(fe_log.read_text(), 500)
                return res

            results_dir = app_dir / ".gate-results"
            clear_stale_results(results_dir)
            test_env = {**os.environ, "API_URL": f"http://127.0.0.1:{api_port}", "WEB_URL": f"http://127.0.0.1:{web_port}",
                        "GATE_RESULTS_DIR": str(results_dir)}
            def pytest_local(args: list[str], junit: Path) -> subprocess.CompletedProcess:
                return _run([sys.executable, "-m", "pytest", *args, "-q", "-p", "no:cacheprovider",
                             f"--junitxml={junit}"], cwd=app_dir / "tests", env=test_env, timeout=600)

            def on_fail_local(check: str) -> None:
                res.logs["backend"] = _tail(be_log.read_text(errors="replace"))
                if check == "ui_smoke":
                    res.logs["browser"] = _tail(browser_state(results_dir), 8000)

            run_test_checks(res, app_dir / "tests", results_dir, pytest_local, on_fail_local)
            return res
        except Exception as e:  # anything unexpected is an infrastructure failure, not an app defect
            res.infra_error = f"{type(e).__name__}: {e}"
            return res
        finally:
            for p in procs:
                p.terminate()
                try:
                    p.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    p.kill()
            try:
                with psycopg.connect(self.pg_admin_url, autocommit=True) as conn:
                    conn.execute(f"DROP DATABASE IF EXISTS {dbname} WITH (FORCE)")
            except Exception:
                pass


class DockerGateRunner:
    """Runs the gate with docker compose on the generated app. Requires Docker Desktop (or Docker Engine)
    with compose v2.24+ (for `!reset` in compose.gate.yml)."""

    def __init__(self, docker: str = "docker", timeout: int = 1200):
        self.docker = docker
        self.timeout = timeout

    def _compose(self, app_dir: Path, project: str, *args: str, timeout: int | None = None) -> subprocess.CompletedProcess:
        cmd = [self.docker, "compose", "-p", project, "-f", "docker-compose.yml", "-f", "compose.gate.yml",
               "--profile", "gate", *args]
        return _run(cmd, cwd=app_dir, timeout=timeout or self.timeout)

    def run(self, app_dir: Path) -> GateResult:
        res = GateResult()
        app_dir = Path(app_dir)
        project = f"svaga-gate-{uuid.uuid4().hex[:8]}"
        results = app_dir / ".gate-results"
        results.mkdir(exist_ok=True)
        clear_stale_results(results)
        try:
            os.chmod(results, 0o777)  # the tests container runs as a non-root user
        except OSError:
            pass
        try:
            for service, check in (("backend", "backend_build"), ("frontend", "frontend_build")):
                r = self._compose(app_dir, project, "build", service)
                ok = r.returncode == 0
                res.logs[check] = _tail(_text(r))
                res.checks.append(GateCheck(name=check, passed=ok, detail="" if ok else error_summary(_text(r))))
                if not ok:
                    return res
            r = self._compose(app_dir, project, "build", "tests")
            if r.returncode != 0:
                res.infra_error = "test image build failed: " + _tail(_text(r), 1500)
                return res

            r = self._compose(app_dir, project, "up", "-d", "--wait", "db", "backend", "frontend")
            logs = self._compose(app_dir, project, "logs", "backend", timeout=60)
            ok = r.returncode == 0
            res.logs["migrate"] = _tail(_text(r) + (logs.stdout or ""))
            if r.returncode != 0:
                res.logs["backend"] = _tail(logs.stdout or "")  # the real error is in the backend's own log
            res.checks.append(GateCheck(name="migrate", passed=ok, detail="" if ok else error_summary((r.stderr or "") + (logs.stdout or ""))))
            if not ok:
                return res

            def pytest_docker(args: list[str], junit: Path) -> subprocess.CompletedProcess:
                return self._compose(app_dir, project, "run", "--rm", "tests", "pytest", *args, "-q",
                                     "-p", "no:cacheprovider", f"--junitxml=/results/{junit.name}")

            def on_fail_docker(check: str) -> None:
                # The server log holds the traceback behind any 500 the tests saw.
                logs = self._compose(app_dir, project, "logs", "backend", "--no-color", "--tail", "300", timeout=60)
                res.logs["backend"] = _tail(_text(logs))
                if check == "ui_smoke":
                    res.logs["browser"] = _tail(browser_state(results), 8000)

            run_test_checks(res, app_dir / "tests", results, pytest_docker, on_fail_docker)
            return res
        except FileNotFoundError:
            res.infra_error = "docker was not found on PATH"
            return res
        except subprocess.TimeoutExpired as e:
            res.infra_error = f"gate step timed out: {e.cmd}"
            return res
        finally:
            try:
                self._compose(app_dir, project, "down", "-v", "--remove-orphans", timeout=120)
            except Exception:
                pass


def default_runner(kind: str | None = None):
    kind = kind or os.environ.get("SVAGA_GATE_RUNNER", "docker")
    return LocalGateRunner() if kind == "local" else DockerGateRunner()
