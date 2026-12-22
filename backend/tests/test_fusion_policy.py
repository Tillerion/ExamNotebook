from backend.cloud.routes import permitted


def test_personal_catalogue_is_read_only():
    root = "/api/v1/providers"
    uuid = "/12345678-1234-1234-1234-123456789abc"
    for verb, suffix in [("POST", ""), ("DELETE", uuid), ("PATCH", uuid),
                         ("PUT", "/slots"), ("POST", uuid + "/test"),
                         ("POST", uuid + "/models/auto-select"), ("GET", uuid + "/models"),
                         ("PUT", "/web-search/config"), ("POST", "/web-search/test")]:
        assert permitted(verb, root + suffix, False)
        assert not permitted(verb, root + suffix, True)
    assert permitted("GET", root, True)
    assert permitted("GET", root + "/slots", True)
    assert not permitted("PUT", "/api/v1/knowledge/parsers/settings", True)


def test_personal_disabled_model_cannot_be_selected(monkeypatch):
    from types import SimpleNamespace
    import pytest
    from backend.cloud import policy
    monkeypatch.setattr(policy, "PERSONAL", True)
    for entry in [None, SimpleNamespace(enabled=False)]:
        cfg = SimpleNamespace(find_model=lambda _: entry)
        with pytest.raises(policy.WorkspaceError) as denied:
            policy.model_mode(cfg, "disabled")
        assert denied.value.status == 403
