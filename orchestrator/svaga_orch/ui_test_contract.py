"""Detect error-copy assertions unsupported by the frozen UI contract."""
import ast


def unsupported_error_copy(source, contract):
    if contract is None:
        return {}
    error_ids = {value['error'] for value in contract.ui.values()}
    descriptions = [rule.description for rule in contract.spec.acceptance if rule.kind == 'ui']
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    conflicts = {}
    for fn in tree.body:
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        aliases = {}

        def resolve(node):
            if isinstance(node, ast.Name):
                return aliases.get(node.id, node)  # noqa: B023 (used within the same iteration)
            return node

        for statement in fn.body:
            if isinstance(statement, ast.Assign):
                for target in statement.targets:
                    if isinstance(target, ast.Name):
                        aliases[target.id] = resolve(statement.value)
            for call in ast.walk(statement):
                if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                        and call.func.attr in ('to_contain_text', 'to_have_text') and call.args):
                    continue
                expected = resolve(call.args[0])
                if not isinstance(expected, ast.Constant) or not isinstance(expected.value, str) or not expected.value:
                    continue
                assertion = call.func.value
                if not (isinstance(assertion, ast.Call) and isinstance(assertion.func, ast.Name)
                        and assertion.func.id == 'expect' and assertion.args):
                    continue
                locator = resolve(assertion.args[0])
                if not (isinstance(locator, ast.Call) and isinstance(locator.func, ast.Attribute)
                        and locator.func.attr == 'get_by_test_id' and locator.args):
                    continue
                ident = resolve(locator.args[0])
                if not isinstance(ident, ast.Constant) or ident.value not in error_ids:
                    continue
                phrase = expected.value
                if any(any(quote + phrase + quote in description for quote in ('"', "'", '`'))
                       for description in descriptions):
                    continue
                conflicts.setdefault(fn.name, []).append(phrase)
    return conflicts


def conflict_message(conflicts):
    return ('UI error text is not specified by the contract: ' + repr(conflicts) +
            '. Do not invent exact error wording. Assert the error is visible and nonempty, '
            'and the invalid submission does not create or change a record. '
            'Start each invalid-input case from a fresh page so stale errors cannot pass.')


def empty_text_filters(source):
    """Find provably empty has_text filters, resolving simple local assignments."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    problems = {}
    for fn in tree.body:
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        values = {}
        for statement in fn.body:
            if isinstance(statement, ast.Assign):
                value = statement.value
                if isinstance(value, ast.Name):
                    value = values.get(value.id)
                for target in statement.targets:
                    if isinstance(target, ast.Name):
                        values[target.id] = value
            for node in ast.walk(statement):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'filter'):
                    continue
                for keyword in node.keywords:
                    value = values.get(keyword.value.id) if isinstance(keyword.value, ast.Name) else keyword.value
                    if keyword.arg == 'has_text' and isinstance(value, ast.Constant) and isinstance(value.value, str) and not value.value.strip():
                        problems.setdefault(fn.name, []).append(source.splitlines()[node.lineno - 1].strip())
    return problems


def empty_filter_message():
    return ('An empty or whitespace-only has_text filter matches every row, not an empty-name record. '
            'For invalid input, wait for the initial list response, record the existing rows, '
            'assert a nonempty validation error and unchanged rows after submission and refresh. '
            'Use a nonempty unique marker to check that no invalid record was created. '
            'Never clear or hide existing records to satisfy an invalid-input test.')


def unscoped_zero_row_counts(source, contract):
    """Generated browser tests share seeded data and cannot assume an empty table."""
    if contract is None:
        return {}
    row_ids = {item['row'] for item in contract.ui.values()}
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    problems = {}
    for fn in tree.body:
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        aliases = {}
        def resolve(node):
            return aliases.get(node.id, node) if isinstance(node, ast.Name) else node  # noqa: B023
        for statement in fn.body:
            if isinstance(statement, ast.Assign):
                for target in statement.targets:
                    if isinstance(target, ast.Name):
                        aliases[target.id] = resolve(statement.value)
            for call in ast.walk(statement):
                if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                        and call.func.attr == 'to_have_count' and call.args):
                    continue
                count = resolve(call.args[0])
                if not isinstance(count, ast.Constant) or count.value != 0:
                    continue
                assertion = call.func.value
                if not (isinstance(assertion, ast.Call) and isinstance(assertion.func, ast.Name)
                        and assertion.func.id == 'expect' and assertion.args):
                    continue
                locator = resolve(assertion.args[0])
                if not (isinstance(locator, ast.Call) and isinstance(locator.func, ast.Attribute)
                        and locator.func.attr == 'get_by_test_id' and locator.args):
                    continue
                ident = resolve(locator.args[0])
                if isinstance(ident, ast.Constant) and ident.value in row_ids:
                    problems.setdefault(fn.name, []).append(source.splitlines()[call.lineno - 1].strip())
    return problems


def zero_row_message():
    return ('Do not assert that the entire table has zero rows: the verification database contains '
            'seed and other test records. For invalid submissions, wait for initial loading, capture '
            'existing rows and assert they remain unchanged and visible after submission and refresh. '
            'For deletion, scope the locator to the unique record created by this test. '
            'Never hide existing rows to satisfy validation tests.')
