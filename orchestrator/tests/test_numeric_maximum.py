import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from svaga_contracts import AppSpec, build_contract
from svaga_orch.workspace import render_contract_test, render_schemas_py


def bounded(kind='integer', minimum=1, maximum=3):
    return build_contract(AppSpec.model_validate({
        'app_name':'Bounded tracker','summary':'Track bounded numeric values',
        'entities':[{'name':'Record','plural':'records','fields':[
            {'name':'value','type':kind,'minimum':minimum,'maximum':maximum}]}],
        'acceptance':[{'id':'AC-1','kind':'api','description':'Create valid records'}]}))


@pytest.mark.parametrize('kind,low,high,good,bad', [
    ('integer',1,3,[1,2,3],[0,4,1.5]),
    ('number',-2.5,-0.5,[-2.5,-1.0,-0.5],[-3.0,0.0]),
    ('integer',2,2,[2],[1,3]),
    ('integer',None,-3,[-4,-3],[-2]),
    ('integer',2147483647,None,[2147483647],[2147483648]),
])
def test_bounds_agree_across_schema_and_valid_test_data(kind,low,high,good,bad):
    c=bounded(kind,low,high)
    ns={}
    exec(render_schemas_py(c),ns)
    model=ns['RecordCreate']
    schema=c.openapi['components']['schemas']['RecordCreate']
    for value in good:
        model(value=value)
        Draft202012Validator(schema).validate({'value':value})
    for value in bad:
        with pytest.raises(ValidationError):
            model(value=value)
    generated={}
    exec(render_contract_test(c),generated)
    field=c.spec.entities[0].fields[0].model_dump()
    for _ in range(100):
        value=generated['_value'](field)
        model(value=value)
        Draft202012Validator(schema).validate({'value':value})
    if high is not None:
        assert f'CHECK (value <= {float(high)!r})' in c.ddl


@pytest.mark.parametrize('kind,low,high', [('string',None,3),('integer',4,3),('integer',1.1,1.2),('number',0,float('inf')),('integer',None,-2147483649)])
def test_invalid_bound_definitions_rejected(kind,low,high):
    with pytest.raises(ValidationError):
        bounded(kind,low,high)


def test_acceptance_upper_bound_requires_structured_maximum():
    data=bounded().spec.model_dump()
    data['entities'][0]['fields'][0]['maximum']=None
    data['acceptance'][0]['description']='A value greater than 3 is rejected with 422'
    with pytest.raises(ValidationError,match='maximum'):
        AppSpec.model_validate(data)


def test_contract_gate_checks_custom_bounds_on_create_and_update():
    ns={}
    exec(render_contract_test(bounded()),ns)
    assert ('records','value',0) in ns['_BOUNDARIES']
    assert ('records','value',4) in ns['_BOUNDARIES']


def test_boolean_ui_assertions_use_saved_state_not_invented_copy():
    from svaga_orch.agents import check_ui_tests
    from svaga_orch.parsing import ParseError
    data=bounded().spec.model_dump()
    data['entities'][0]['fields'].append({'name':'completed','type':'boolean'})
    c=build_contract(AppSpec.model_validate(data))
    with pytest.raises(ParseError,match='Boolean display'):
        check_ui_tests('def test_ui(page):\n    expect(row).to_contain_text("true")',c)
    check_ui_tests('def test_ui(page):\n    expect(page.get_by_test_id("records-input-completed")).to_be_checked()',c)
