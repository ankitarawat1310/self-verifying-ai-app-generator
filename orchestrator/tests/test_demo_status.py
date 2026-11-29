import ast

import pytest

from svaga_orch.demo import plant_status_bug


@pytest.mark.parametrize("imports,value", [
    ("", "201"),
    ("from fastapi import status", "status.HTTP_201_CREATED"),
    ("from starlette import status as st", "st.HTTP_201_CREATED"),
    ("from starlette.status import HTTP_201_CREATED as CREATED", "CREATED"),
])
def test_created_expressions(imports,value):
    src = imports + '\n# status_code=201 must not be edited here\n@router.post(\n    "/api/items",\n    status_code = ' + value + ',\n)\ndef create():\n    return {}\n'
    changed = plant_status_bug(src)
    assert changed == src.replace('status_code = ' + value, 'status_code = 200')
    ast.parse(changed)

def test_non_post_and_unknown_constant_untouched():
    assert plant_status_bug('@router.get("/", status_code=201)\ndef read(): pass') is None
    assert plant_status_bug('@router.post("/", status_code=custom.HTTP_201_CREATED)\ndef create(): pass') is None
