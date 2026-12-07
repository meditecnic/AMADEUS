"""HTTP provider failures disclose only fixed text or safe provider status."""

from unittest.mock import AsyncMock, Mock

from app.routers import providers
from app.services.provider_adapters import ProviderRequestError

PROFILE_ID = "custom:11111111-1111-1111-1111-111111111111"
SETTINGS = {
    "base_url": "http://127.0.0.1:1234/v1",
    "default_model": "test-model",
    "display_name": "Test provider",
}
OPERATIONS = [
    ("create", "POST", "/custom-profiles", "save_provider_configuration"),
    ("update", "PATCH", f"/custom-profiles/{PROFILE_ID}", "save_provider_configuration"),
    ("disable", "DELETE", f"/custom-profiles/{PROFILE_ID}", "soft_disable_provider_configuration"),
    ("legacy", "PATCH", "/custom/configuration", "save_provider_configuration"),
]


def _submit_failure(app_client, monkeypatch, operation, method, path, target, error):
    with monkeypatch.context() as m:
        m.setattr(
            providers,
            "get_provider_configuration",
            AsyncMock(return_value={**SETTINGS, "enabled": True}),
        )
        m.setattr(providers, "unregister_custom_provider", Mock())
        m.setattr(providers, target, AsyncMock(side_effect=error))
        kwargs = {} if operation == "disable" else {"json": SETTINGS}
        return app_client.request(method, f"/api/providers{path}", **kwargs)


def test_unexpected_provider_errors_are_private(app_client, monkeypatch, caplog):
    for operation, method, path, target in OPERATIONS:
        for error_type in (RuntimeError, OSError):
            caplog.clear()
            response = _submit_failure(
                app_client,
                monkeypatch,
                operation,
                method,
                path,
                target,
                error_type(
                    "register secret-marker-123 https://internal.invalid/private\n"
                    "C:\\private\\configuration.db 参数"
                ),
            )
            code, message = (
                ("provider_disable_failed", "Provider disable failed")
                if operation == "disable"
                else ("provider_register_failed", "Provider registration failed")
            )

            assert response.status_code == 500
            assert "secret-marker-123" not in response.text
            assert response.json() == {"detail": {"code": code, "message": message}}
            records = [record for record in caplog.records if record.name == providers.__name__]
            assert len(records) == 1
            assert error_type.__name__ in records[0].getMessage()
            assert "secret-marker-123" not in caplog.text
            assert records[0].exc_info is None


def test_provider_request_error_preserves_safe_status(app_client, monkeypatch):
    for operation, method, path, target in OPERATIONS:
        for status in (401, 403):
            error = ProviderRequestError("custom", status)
            response = _submit_failure(app_client, monkeypatch, operation, method, path, target, error)
            code = {
                "create": "provider_persist_failed",
                "update": "provider_register_failed",
                "disable": "provider_disable_failed",
                "legacy": "provider_register_failed",
            }[operation]

            assert response.status_code == 500
            assert str(status) in response.json()["detail"]["message"]
            assert response.json() == {"detail": {"code": code, "message": str(error)}}


def test_create_error_classification_is_unchanged(app_client, monkeypatch):
    for text, code, message in (
        ("REGISTER failed", "provider_register_failed", "Provider registration failed"),
        ("ADAPTER failed", "provider_register_failed", "Provider registration failed"),
        ("database locked", "provider_persist_failed", "Provider persistence failed"),
    ):
        with monkeypatch.context() as m:
            m.setattr(
                providers,
                "save_provider_configuration",
                AsyncMock(side_effect=RuntimeError(f"{text} secret-marker-123")),
            )
            response = app_client.post(
                "/api/providers/custom-profiles",
                json={
                    "display_name": "Test provider",
                    "base_url": "http://127.0.0.1:1234/v1",
                    "default_model": "test-model",
                },
            )

        assert response.status_code == 500
        assert "secret-marker-123" not in response.text
        assert response.json() == {"detail": {"code": code, "message": message}}
