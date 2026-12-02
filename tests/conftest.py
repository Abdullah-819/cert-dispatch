import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.config import Settings, get_settings
from app.db import Base, get_session, make_engine
from app.main import create_app


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        upload_dir=str(tmp_path / "uploads"),
        log_dir=str(tmp_path / "logs"),
        retry_backoff_base_seconds=0.01,
        retry_jitter_seconds=0.0,
        _env_file=None,
    )


@pytest.fixture
def engine(settings):
    eng = make_engine(settings.database_url)
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def session_factory(engine):
    return sessionmaker(bind=engine, expire_on_commit=False)


@pytest.fixture
def client(settings, session_factory):
    app = create_app(session_factory)

    def _session():
        with session_factory() as s:
            yield s

    app.dependency_overrides[get_session] = _session
    app.dependency_overrides[get_settings] = lambda: settings
    with TestClient(app) as c:
        yield c


@pytest.fixture
def fake_smtp():
    """Start a fake SMTP server; configure behaviour via attributes before sending."""
    from tests.fake_smtp import start_fake_smtp

    fake, controller = start_fake_smtp()
    yield fake
    controller.stop()


@pytest.fixture
def smtp_settings(fake_smtp):
    from app.schemas import SmtpSettings
    from tests.fake_smtp import PASSWORD, USER

    return SmtpSettings(
        host=fake_smtp.host,
        port=fake_smtp.port,
        security="none",
        username=USER,
        password=PASSWORD,
        from_address="certs@example.org",
        from_name="Cert Team",
    )
