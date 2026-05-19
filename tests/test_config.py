from app.core.config import settings


def test_settings():
    assert settings.model is not None
    assert settings.embedding is not None
