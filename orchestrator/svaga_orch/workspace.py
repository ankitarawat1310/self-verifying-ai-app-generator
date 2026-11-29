"""The generated app on disk: fixed template + contract files + agent output.

Files are grouped by who may change them:
- TEMPLATE: copied from svaga_orch/template, never edited by agents.
- CONTRACT: compiled from the frozen contract (contract.json, openapi.json, 001_init.sql, api.ts).
- TESTS: written by the Test writer before any code exists. Repairs may never touch them.
- AGENT: written by the builders, and the only files a repair may change.
"""

from __future__ import annotations

import json
import re
import shutil
from importlib.resources import as_file, files
from pathlib import Path

from svaga_contracts import Contract, compute_build_hash, link_fields

EXCLUDE_DIRS = {"node_modules", "dist", ".gate-results", "__pycache__", ".pytest_cache", ".venv"}

TEST_FILES = ("tests/test_api.py", "tests/test_ui_smoke.py")
CONFORMANCE_TEST = "tests/test_contract.py"  # generated from the contract, never by a model
DB_AGENT_FILES = ("backend/app/repository.py", "backend/migrations/002_seed.sql")
BACKEND_AGENT_FILES = ("backend/app/routes.py",)
FRONTEND_AGENT_FILES = ("frontend/src/App.tsx",)
CONTRACT_FILES = (
    "contract.json",
    "openapi.json",
    "backend/migrations/001_init.sql",
    "backend/app/schemas.py",
    "frontend/src/api.ts",
)

PYTHON_REPAIRABLE = ("backend/app/routes.py", "backend/app/repository.py", "backend/migrations/002_seed.sql")
TYPESCRIPT_REPAIRABLE = ("frontend/src/App.tsx",)
# Apps with several entities: one module per entity, written by the Frontend agent, imported by a generated App.tsx.
SECTIONS_DIR = "frontend/src/sections"


def is_typescript_repairable(path: str) -> bool:
    if path in TYPESCRIPT_REPAIRABLE:
        return True
    rest = path[len(SECTIONS_DIR) + 1:] if path.startswith(SECTIONS_DIR + "/") else ""
    return bool(re.fullmatch(r"[A-Za-z]\w*\.tsx", rest))

# Fixed template files that define how the app is built, run and tested. Together with the contract and the
# tests they are protected: their hashes are recorded before the first gate and checked before every gate.
TEMPLATE_FIXED = (
    "docker-compose.yml", "compose.gate.yml",
    "backend/Dockerfile", "backend/requirements.txt", "backend/app/db.py", "backend/app/main.py",
    "frontend/Dockerfile", "frontend/package.json", "frontend/package-lock.json", "frontend/vite.config.ts",
    "frontend/tsconfig.json", "frontend/nginx.conf",
    "tests/Dockerfile", "tests/conftest.py", "tests/requirements.txt", "tests/pytest.ini",
)
PROTECTED_FILES = CONTRACT_FILES + TEST_FILES + (CONFORMANCE_TEST,) + TEMPLATE_FIXED

TS_TYPES = {
    "string": "string",
    "text": "string",
    "integer": "number",
    "number": "number",
    "boolean": "boolean",
    "date": "string",
    "datetime": "string",
}


def slugify(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s or "svaga-app"


def singular_snake(entity_name: str) -> str:
    """Item -> item, StockMove -> stock_move."""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", entity_name).lower()


def repository_api(contract: Contract) -> list[str]:
    """Exact function signatures the Database agent must write and the Backend agent must call."""
    sigs = []
    for e in contract.spec.entities:
        s = singular_snake(e.name)
        sigs += [
            f"list_{e.plural}() -> list[dict]",
            f"get_{s}(id: int) -> dict | None",
            f"create_{s}(data: dict) -> dict",
            f"update_{s}(id: int, data: dict) -> dict | None",
            f"delete_{s}(id: int) -> bool",
        ]
    return sigs


PY_TYPES = {
    "string": "str",
    "text": "str",
    "integer": "int",
    "number": "float",
    "boolean": "bool",
    "date": "date",
    "datetime": "datetime",
}


def render_schemas_py(contract: Contract) -> str:
    """Pydantic models generated from the contract, so field types cannot drift from the API and the database.

    Batch run 1: model-written schemas declared dates as str and numbers as Decimal, and the API then rejected
    its own responses (500). Integers, numbers and booleans are strict, so "5" or "yes" is a 422, as the
    contract's validation rules expect; JSON integers are still accepted for number fields.
    """
    out = [
        '"""Generated from the frozen contract. Do not edit: regenerate from contract.json."""',
        "",
        "from datetime import date, datetime  # noqa: F401",
        "",
        "from pydantic import BaseModel, ConfigDict, Field",
    ]
    for e in contract.spec.entities:
        out += ["", "", f"class {e.name}Create(BaseModel):", '    model_config = ConfigDict(extra="forbid")']
        for f in e.fields:
            args = []
            if f.type in ("integer", "number", "boolean"):
                args.append("strict=True")
            if f.type == "string":
                args.append("max_length=255")
            if f.required and f.type in ("string", "text"):
                args.append("min_length=1")
                args.append("pattern=r'\\S'")
            if f.type == "integer":
                args += [f"ge={max(-2147483648, f.minimum) if f.minimum is not None else -2147483648!r}",
                         f"le={min(2147483647, f.maximum) if f.maximum is not None else 2147483647!r}"]
            else:
                if f.minimum is not None:
                    args.append(f"ge={f.minimum:g}")
                if f.maximum is not None:
                    args.append(f"le={f.maximum!r}")
            t = PY_TYPES[f.type]
            if f.default is not None:
                out.append(f"    {f.name}: bool = Field(default={f.default!r}, strict=True)")
            elif f.required:
                default = f"Field({', '.join(args)})" if args else None
                out.append(f"    {f.name}: {t}" + (f" = {default}" if default else ""))
            else:
                out.append(f"    {f.name}: {t} | None = Field(default=None{''.join(', ' + a for a in args)})")
        out += [
            "",
            "",
            f"class {e.name}({e.name}Create):",
            '    model_config = ConfigDict(extra="ignore")',
            "    id: int",
            "    created_at: datetime",
        ]
    return "\n".join(out) + "\n"


def render_api_ts(contract: Contract) -> str:
    """Typed fetch client generated from the contract, so the frontend cannot drift from the API."""
    out = [
        "// Generated from the frozen contract. Do not edit: regenerate from contract.json.",
        "",
        "export class ApiError extends Error {",
        "  status: number;",
        "  detail: unknown;",
        "  constructor(status: number, detail: unknown) {",
        "    super(`API error ${status}`);",
        "    this.status = status;",
        "    this.detail = detail;",
        "  }",
        "}",
        "",
        "async function request<T>(path: string, init?: RequestInit): Promise<T> {",
        '  const res = await fetch(path, { ...init, headers: { "Content-Type": "application/json" } });',
        "  if (!res.ok) {",
        "    let detail: unknown = null;",
        "    try {",
        "      detail = await res.json();",
        "    } catch {",
        "      detail = null;",
        "    }",
        "    throw new ApiError(res.status, detail);",
        "  }",
        "  if (res.status === 204) return undefined as T;",
        "  return (await res.json()) as T;",
        "}",
    ]
    for e in contract.spec.entities:
        fields = []
        for f in e.fields:
            t = TS_TYPES[f.type]
            fields.append(f"  {f.name}?: {t};" if f.default is not None else (f"  {f.name}: {t};" if f.required else f"  {f.name}?: {t} | null;"))
        out += [
            "",
            f"export interface {e.name}Input {{",
            *fields,
            "}",
            "",
            f"export interface {e.name} extends {e.name}Input {{",
            "  id: number;",
            "  created_at: string;",
            "}",
            "",
            f"export const {e.plural}Api = {{",
            f'  list: () => request<{e.name}[]>("/api/{e.plural}"),',
            f"  get: (id: number) => request<{e.name}>(`/api/{e.plural}/${{id}}`),",
            f"  create: (body: {e.name}Input) =>",
            f'    request<{e.name}>("/api/{e.plural}", {{ method: "POST", body: JSON.stringify(body) }}),',
            f"  update: (id: number, body: {e.name}Input) =>",
            f'    request<{e.name}>(`/api/{e.plural}/${{id}}`, {{ method: "PUT", body: JSON.stringify(body) }}),',
            f'  remove: (id: number) => request<void>(`/api/{e.plural}/${{id}}`, {{ method: "DELETE" }}),',
            "};",
        ]
    return "\n".join(out) + "\n"


class AppWorkspace:
    def __init__(self, root: Path):
        self.root = Path(root)

    # ---- creation -------------------------------------------------------------------------------
    def init_from_template(self, contract: Contract) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        with as_file(files("svaga_orch").joinpath("template")) as tpl:
            shutil.copytree(tpl, self.root, dirs_exist_ok=True, ignore=shutil.ignore_patterns(*EXCLUDE_DIRS))
        subs = {
            "__APP_NAME__": contract.spec.app_name,
            "__APP_SLUG__": slugify(contract.spec.app_name),
            "__APP_SUMMARY__": contract.spec.summary,
        }
        for p in self.root.rglob("*"):
            if p.is_file() and p.suffix in {".yml", ".md", ".py", ".html", ".json", ".example"}:
                text = p.read_text(encoding="utf-8")
                new = text
                for k, v in subs.items():
                    new = new.replace(k, v)
                if new != text:
                    p.write_text(new, encoding="utf-8")
        self.write("contract.json", contract.to_json() + "\n")
        self.write("openapi.json", json.dumps(contract.openapi, indent=2) + "\n")
        self.write("backend/migrations/001_init.sql", contract.ddl)
        self.write("frontend/src/api.ts", render_api_ts(contract))
        self.write("backend/app/schemas.py", render_schemas_py(contract))
        self.write(CONFORMANCE_TEST, render_contract_test(contract))

    # ---- file access ----------------------------------------------------------------------------
    def write(self, rel: str, content: str) -> None:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")

    def write_many(self, files_: dict[str, str]) -> None:
        for rel, content in files_.items():
            self.write(rel, content)

    def read(self, rel: str) -> str:
        return (self.root / rel).read_text(encoding="utf-8")

    def exists(self, rel: str) -> bool:
        return (self.root / rel).is_file()

    def shipped_files(self) -> dict[str, bytes]:
        """Every file that goes into the bundle, keyed by forward-slash relative path."""
        out = {}
        for p in sorted(self.root.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(self.root)
            if any(part in EXCLUDE_DIRS for part in rel.parts):
                continue
            if rel.name in {"manifest.json", "verification_report.json"}:
                continue
            out[rel.as_posix()] = p.read_bytes()
        return out

    def typescript_files(self) -> list[str]:
        """The frontend files the agent wrote and repair may change: App.tsx, or the section modules."""
        sections = self.root / SECTIONS_DIR
        found = [f"{SECTIONS_DIR}/{p.name}" for p in sorted(sections.glob("*.tsx"))] if sections.is_dir() else []
        return found or [p for p in TYPESCRIPT_REPAIRABLE if self.exists(p)]

    def build_hash(self) -> str:
        return compute_build_hash(self.shipped_files())[0]

    def file_hashes(self, rels: tuple[str, ...] | list[str]) -> dict[str, str]:
        import hashlib

        return {r: hashlib.sha256((self.root / r).read_bytes()).hexdigest() for r in rels if self.exists(r)}


_CONFORMANCE_TEMPLATE = '''"""Contract conformance, generated by SVAGA from the frozen contract. No agent or repair writes this file.

It checks that the running backend exposes every route of the contract and returns the contract's status codes:
201 on create, 404 for a missing id, 422 for invalid input, 409 for a duplicate unique value, 204 on delete.
"""

import json
import re
import uuid

import pytest
import math

SPEC = json.loads(__SPEC__)
ROUTES = json.loads(__ROUTES__)
LINKS = json.loads(__LINKS__)
ENTITIES = [e["plural"] for e in SPEC["entities"]]


def _norm(path: str) -> str:
    return re.sub(r"\\{[^}]+\\}", "{}", path)


def _value(field: dict):
    t, low, high = field["type"], field.get("minimum"), field.get("maximum")
    if t in ("string", "text"):
        return f"{field['name']}-{uuid.uuid4().hex[:8]}"
    if t == "integer":
        lo = max(-2147483648, math.ceil(low) if low is not None else -2147483648)
        hi = min(2147483647, math.floor(high) if high is not None else 2147483647)
        start = min(hi, max(lo, 1))
        return start + uuid.uuid4().int % min(1000, hi - start + 1)
    if t == "number":
        value = max(low, 1.5) if low is not None else 1.5
        return float(min(value, high) if high is not None else value)
    if t == "boolean":
        return True
    if t == "date":
        return "2024-01-31"
    return "2024-01-31T09:30:00Z"


def _entity(plural: str) -> dict:
    return next(e for e in SPEC["entities"] if e["plural"] == plural)


def _body(plural: str, api) -> dict:
    body = {f["name"]: _value(f) for f in _entity(plural)["fields"]}
    for field, target in LINKS.get(plural, {}).items():
        parent = api.post(f"/api/{target}", json=_body(target, api))
        assert parent.status_code == 201, f"creating the linked {target} row failed: {parent.text[:300]}"
        body[field] = parent.json()["id"]
    return body


@pytest.mark.parametrize("plural", ENTITIES)
def test_list_newest_first(api, plural):
    created = []
    try:
        for _ in range(2):
            response = api.post(f"/api/{plural}", json=_body(plural, api))
            assert response.status_code == 201
            created.append(response.json()["id"])
        response = api.get(f"/api/{plural}")
        assert response.status_code == 200
        ids = [row["id"] for row in response.json()]
        assert all(row_id in ids for row_id in created)
        assert ids == sorted(ids, reverse=True), "List must return newest first (id descending)"
    finally:
        for row_id in created:
            api.delete(f"/api/{plural}/{row_id}")


def test_every_contract_route_exists(api):
    doc = api.get("/openapi.json").json()
    served = {(_norm(p), m.lower()) for p, ops in doc.get("paths", {}).items() for m in ops}
    missing = [f"{m.upper()} {p}" for p, methods in ROUTES.items() for m in methods if (_norm(p), m) not in served]
    assert not missing, f"routes in the contract that the backend does not serve: {missing}"


@pytest.mark.parametrize("plural", ENTITIES)
def test_create_get_delete_status_codes(api, plural):
    r = api.post(f"/api/{plural}", json=_body(plural, api))
    assert r.status_code == 201, f"create should return 201, got {r.status_code}: {r.text[:300]}"
    row = r.json()
    assert isinstance(row.get("id"), int), "created row must include its integer id"
    assert api.get(f"/api/{plural}/{row['id']}").status_code == 200
    assert api.delete(f"/api/{plural}/{row['id']}").status_code == 204
    assert api.get(f"/api/{plural}/{row['id']}").status_code == 404


@pytest.mark.parametrize("plural", ENTITIES)
def test_missing_id_returns_404(api, plural):
    assert api.get(f"/api/{plural}/987654321").status_code == 404


@pytest.mark.parametrize("plural", ENTITIES)
def test_unknown_field_returns_422(api, plural):
    r = api.post(f"/api/{plural}", json={**_body(plural, api), "not_a_contract_field": 1})
    assert r.status_code == 422, f"a body with a field outside the contract should return 422, got {r.status_code}"


_REQUIRED_TEXT = [(e["plural"], f["name"]) for e in SPEC["entities"] for f in e["fields"]
                  if f.get("required") and f["type"] in ("string", "text")]


@pytest.mark.parametrize("plural,field", _REQUIRED_TEXT)
def test_empty_required_text_returns_422(api, plural, field):
    body = _body(plural, api)
    invalid = {**body, field: ""}
    # Repeat the exact request: a duplicate conflict must never masquerade as validation.
    for _ in range(2):
        r = api.post(f"/api/{plural}", json=invalid)
        assert r.status_code == 422, f"empty {field} should return 422, got {r.status_code}: {r.text[:300]}"
    created = api.post(f"/api/{plural}", json=body)
    assert created.status_code == 201, created.text[:300]
    row_id = created.json()["id"]
    try:
        r = api.put(f"/api/{plural}/{row_id}", json=invalid)
        assert r.status_code == 422, f"empty {field} on update should return 422, got {r.status_code}"
        assert api.get(f"/api/{plural}/{row_id}").json()[field] == body[field]
    finally:
        api.delete(f"/api/{plural}/{row_id}")


_BOUNDARIES = [(p, f, "   ") for p, f in _REQUIRED_TEXT]
_BOUNDARIES += [(e["plural"], f["name"], value) for e in SPEC["entities"] for f in e["fields"]
                if f["type"] == "integer" for value in (-2147483649, 2147483648)]
_BOUNDARIES += [(e["plural"], f["name"], value) for e in SPEC["entities"] for f in e["fields"]
                if f["type"] in ("integer", "number")
                for value in ([math.ceil(f["minimum"]) - 1 if f["type"] == "integer" else math.nextafter(f["minimum"], -math.inf)] if f.get("minimum") is not None else [])
                + ([math.floor(f["maximum"]) + 1 if f["type"] == "integer" else math.nextafter(f["maximum"], math.inf)] if f.get("maximum") is not None else [])]


@pytest.mark.parametrize("plural,field,value", _BOUNDARIES)
def test_validation_boundaries_return_422(api, plural, field, value):
    body = _body(plural, api)
    invalid = {**body, field: value}
    r = api.post(f"/api/{plural}", json=invalid)
    assert r.status_code == 422, f"invalid {field} should return 422, got {r.status_code}: {r.text[:300]}"
    created = api.post(f"/api/{plural}", json=body)
    assert created.status_code == 201, created.text[:300]
    row_id = created.json()["id"]
    try:
        r = api.put(f"/api/{plural}/{row_id}", json=invalid)
        assert r.status_code == 422, f"invalid {field} on update should return 422, got {r.status_code}"
        assert api.get(f"/api/{plural}/{row_id}").json()[field] == body[field]
    finally:
        api.delete(f"/api/{plural}/{row_id}")


_UNIQUE = [(e["plural"], f["name"]) for e in SPEC["entities"] for f in e["fields"] if f.get("unique")]


@pytest.mark.parametrize("plural,field", _UNIQUE or [pytest.param(None, None, marks=pytest.mark.skip("no unique fields"))])
def test_duplicate_unique_value_returns_409(api, plural, field):
    body = _body(plural, api)
    first = api.post(f"/api/{plural}", json=body)
    assert first.status_code == 201, first.text[:300]
    again = {**_body(plural, api), field: body[field]}
    r = api.post(f"/api/{plural}", json=again)
    assert r.status_code == 409, f"duplicate {field} should return 409, got {r.status_code}"
    api.delete(f"/api/{plural}/{first.json()['id']}")
'''


def render_contract_test(contract: Contract) -> str:
    """The conformance test file for the gate's `contract` check."""
    methods = {"get", "post", "put", "patch", "delete"}
    routes = {p: sorted(m for m in ops if m in methods) for p, ops in contract.openapi["paths"].items()}
    spec = json.dumps(contract.spec.model_dump(mode="json"))
    links: dict[str, dict[str, str]] = {}
    for (plural, field), target in link_fields(contract.spec).items():
        links.setdefault(plural, {})[field] = target
    return (_CONFORMANCE_TEMPLATE.replace("__SPEC__", repr(spec))
            .replace("__ROUTES__", repr(json.dumps(routes)))
            .replace("__LINKS__", repr(json.dumps(links))))
