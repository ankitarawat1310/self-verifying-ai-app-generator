"""Batch 13-A: sections that use a type from api.ts without importing it are completed, not rejected."""

import shutil
from pathlib import Path

import pytest
from test_step4_regressions import _section_answer, _two_entity_contract

from svaga_orch.agents import add_missing_api_imports, check_api_imports, frontend_agent
from svaga_orch.llm import ScriptedLLM
from svaga_orch.workspace import render_api_ts

API = render_api_ts(_two_entity_contract())


def test_adds_a_new_import_after_the_last_import():
    src = 'import { useState } from "react";\n\nexport default function S() { const x: Item[] = []; void itemsApi; return null; }\n'
    out = add_missing_api_imports(src, API, "../api")
    assert 'import { type Item, itemsApi } from "../api";' in out
    assert out.index('from "react"') < out.index('from "../api"')
    check_api_imports(out, API)


def test_extends_an_existing_import_and_keeps_type_only_imports_valid():
    out = add_missing_api_imports('import { itemsApi } from "../api";\nconst a: Item | null = null; void itemsApi;\n',
                                  API, "../api")
    assert 'import { itemsApi, type Item } from "../api";' in out
    out = add_missing_api_imports('import type { Item } from "../api";\nconst s: Supplier[] = []; void itemsApi;\n',
                                  API, "../api")
    assert 'import type { Item, Supplier } from "../api";' in out and 'import { itemsApi } from "../api";' in out
    check_api_imports(out, API)


def test_nothing_missing_leaves_the_file_unchanged():
    src = 'import { itemsApi, type Item } from "../api";\nconst a: Item[] = []; void itemsApi;\n'
    assert add_missing_api_imports(src, API, "../api") == src


def test_section_without_its_type_import_is_accepted_first_time():
    c = _two_entity_contract()
    broken = _section_answer(c, "items").replace('import type { Item } from "../api";\n', "")
    llm = ScriptedLLM({"frontend_agent": [broken, _section_answer(c, "suppliers")]})
    out = frontend_agent(llm, c, API)
    assert llm.calls["frontend_agent"] == 2 and not out.rejections
    assert 'type Item' in out.files["frontend/src/sections/ItemsSection.tsx"]
    web = Path(__file__).resolve().parents[2] / "platform/web/node_modules/typescript/bin/tsc"
    if not web.is_file() or not shutil.which("node"):
        pytest.skip("compiled check needs the platform/web TypeScript toolchain")
