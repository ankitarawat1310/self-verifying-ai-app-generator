from svaga_platform.preview import Preview, PreviewManager


def test_old_expiry_cannot_stop_replacement(tmp_path, monkeypatch):
    mgr = PreviewManager(tmp_path)
    old = Preview('same', 'old', tmp_path, 1, 'http://localhost:1', status='running')
    new = Preview('same', 'new', tmp_path, 2, 'http://localhost:2', status='running')
    mgr.previews['same'] = new
    stopped=[]
    monkeypatch.setattr(mgr,'stop',lambda run_id: stopped.append(run_id))
    mgr._expire(old)
    assert stopped == []
    mgr._expire(new)
    assert stopped == ['same']
