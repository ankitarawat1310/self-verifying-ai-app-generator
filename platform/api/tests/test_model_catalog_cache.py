from svaga_platform import runs


def test_model_catalog_cache_and_configuration_change(monkeypatch):
    monkeypatch.setattr(runs, '_catalog_cache', None)
    calls = []
    def load():
        calls.append(1)
        return {'models': ['a'], 'repair_error': None}
    monkeypatch.setattr(runs, '_load_model_catalog', load)
    runs.model_catalog()
    runs.model_catalog()
    assert len(calls) == 1
    monkeypatch.setenv('REPAIR_MODEL', 'changed')
    runs.model_catalog()
    assert len(calls) == 2


def test_expired_model_catalog_refreshes(monkeypatch):
    monkeypatch.setattr(runs, '_catalog_cache', None)
    clock = [0]
    monkeypatch.setattr(runs.time, 'monotonic', lambda: clock[0])
    calls = []
    monkeypatch.setattr(runs, '_load_model_catalog', lambda: calls.append(1) or {'repair_error': 'offline'})
    runs.model_catalog()
    clock[0] = 6
    runs.model_catalog()
    assert len(calls) == 2
