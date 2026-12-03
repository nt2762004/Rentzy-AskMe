"""Runtime health follows outages/recovery without changing dependency data."""

import asyncio
from contextlib import contextmanager
from threading import Event
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.dialects import postgresql

from app.api.v1 import health
from app.core.config import settings
from app.core.readiness import ReadinessMonitor, ReadinessState
from app.services import readiness_probes as probes


def test_cached_readiness_starts_false_recovers_and_expires(monkeypatch):
    now = [0.0]
    state = ReadinessState(clock=lambda: now[0])
    monkeypatch.setattr(health, "readiness_state", state)
    app = FastAPI()
    app.include_router(health.router)
    client = TestClient(app)
    assert client.get("/ready").status_code == 503
    state.update(dict.fromkeys(["postgres", "redis", "qdrant"], True))
    response = client.get("/ready")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["checked_at"].endswith("+00:00")
    state.update({"postgres": True, "redis": False, "qdrant": True})
    assert client.get("/ready").status_code == 503
    state.update(dict.fromkeys(["postgres", "redis", "qdrant"], True))
    assert client.get("/ready").status_code == 200
    now[0] = 31
    assert not any(client.get("/ready").json()["components"].values())
    assert client.get("/health").status_code == 200


def test_monitor_runs_read_only_probes_again_after_outage():
    state = ReadinessState()
    healthy = [False]
    def flaky():
        if not healthy[0]:
            raise ConnectionError()
        return True
    monitor = ReadinessMonitor(state, dict.fromkeys(["postgres", "redis", "qdrant"], flaky))
    async def scenario():
        await monitor.refresh()
        assert not state.ready()
        healthy[0] = True
        await monitor.refresh()
        assert state.ready()
    asyncio.run(scenario())


def test_probe_timeout_does_not_spawn_unbounded_threads_or_publish_late_success():
    entered, release = Event(), Event()
    calls = []
    def blocked():
        calls.append(1)
        entered.set()
        release.wait(3)
        return True
    state = ReadinessState()
    monitor = ReadinessMonitor(state, {"postgres": blocked, "redis": lambda: True, "qdrant": lambda: True})
    monitor.timeout_seconds = 0.01
    async def scenario():
        try:
            await monitor.refresh()
            assert entered.is_set()
            await monitor.refresh()
            assert len(calls) == 1
            assert not state.snapshot()["postgres"]
            release.set()
            await monitor._pending["postgres"]
            assert not state.snapshot()["postgres"]
            monitor.timeout_seconds = 1
            await monitor.refresh()
            assert state.ready()
        finally:
            release.set()
    asyncio.run(scenario())


def test_database_probe_checks_schema_without_initializing(monkeypatch, tmp_path):
    from app.db import postgres
    from app.models.document import Base
    engine = create_engine(f"sqlite:///{(tmp_path / 'readiness.db').as_posix()}")
    monkeypatch.setattr(postgres, "engine", engine)
    monkeypatch.setattr(postgres, "init_postgres_db", lambda: pytest.fail("probe must not initialize"))
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")
    try:
        with pytest.raises(Exception):
            probes.probe_database()
        Base.metadata.create_all(engine)
        statements = []
        real_create = probes.create_engine
        def instrumented(*args, **kwargs):
            probe_engine = real_create(*args, **kwargs)
            event.listen(probe_engine, "before_cursor_execute", lambda conn, cur, statement, *a: statements.append(statement))
            return probe_engine
        monkeypatch.setattr(probes, "create_engine", instrumented)
        assert probes.probe_database()
        assert statements and all(statement.lstrip().upper().startswith("SELECT") for statement in statements)
        monkeypatch.setattr(settings, "ENVIRONMENT", "production")
        assert not probes.probe_database()
    finally:
        engine.dispose()


def test_database_probe_uses_transaction_settings_for_pooled_postgres(monkeypatch):
    from app.db import postgres

    calls = []
    in_transaction = [False]

    class Connection:
        def exec_driver_sql(self, statement):
            assert in_transaction[0]
            calls.extend(part.strip() for part in statement.split(';'))

    class ProbeEngine:
        dialect = postgresql.dialect()

        @contextmanager
        def begin(self):
            in_transaction[0] = True
            try:
                yield Connection()
            finally:
                in_transaction[0] = False

        def dispose(self):
            calls.append('disposed')

    def pooled_engine(url, **kwargs):
        # PgBouncer rejects statement/lock timeout options in the handshake.
        assert 'options' not in kwargs['connect_args']
        assert kwargs['connect_args']['connect_timeout'] < ReadinessMonitor.timeout_seconds
        return ProbeEngine()

    monkeypatch.setattr(postgres, 'engine', SimpleNamespace(dialect=SimpleNamespace(name='postgresql'), url='unused'))
    monkeypatch.setattr(probes, 'create_engine', pooled_engine)
    assert probes.probe_database()
    assert calls[:3] == ['SET TRANSACTION READ ONLY', 'SET LOCAL statement_timeout = 2000', 'SET LOCAL lock_timeout = 2000']
    assert calls[-1] == 'disposed'
    assert any('LIMIT' in statement for statement in calls)
    assert not in_transaction[0]


def test_probe_failures_log_reason_without_credentials_and_recover(caplog):
    healthy = [False]

    def pooled_probe():
        if not healthy[0]:
            raise RuntimeError('unsupported startup parameter options postgres://user:private-password@private-host')
        return True

    state = ReadinessState()
    monitor = ReadinessMonitor(state, {'postgres': pooled_probe, 'redis': lambda: True, 'qdrant': lambda: True})

    async def scenario():
        await monitor.refresh()
        await monitor.refresh()
        assert not state.ready()
        healthy[0] = True
        await monitor.refresh()
        assert state.ready()

    asyncio.run(scenario())
    failures = [record for record in caplog.records if 'Readiness:ProbeFailed' in record.message]
    assert len(failures) == 1
    assert 'component=postgres reason=unsupported_startup_parameter' in failures[0].message
    assert 'private-password' not in caplog.text and 'private-host' not in caplog.text


def test_probe_deadline_and_interval_keep_reports_fresh():
    assert ReadinessMonitor.timeout_seconds + ReadinessMonitor.interval_seconds < ReadinessState.max_age_seconds


@pytest.mark.parametrize("size,status,expected", [(123, "green", False), (768, "red", False), (768, "green", True)])
def test_qdrant_probe_checks_collection_config_and_closes(monkeypatch, size, status, expected):
    from app.db import qdrant
    monkeypatch.setattr(settings, "EMBEDDING_DIMENSION", 768)
    calls = []
    def get_collection(name):
        calls.append(name)
        return SimpleNamespace(config=SimpleNamespace(params=SimpleNamespace(vectors=SimpleNamespace(size=size))), status=status)
    client = SimpleNamespace(get_collection=get_collection, close=lambda: calls.append("closed"))
    monkeypatch.setattr(qdrant, "get_qdrant_client", lambda timeout=5: client)
    assert probes.probe_qdrant() is expected
    assert calls == [settings.QDRANT_COLLECTION_NAME, "closed"]


def test_missing_qdrant_collection_is_not_created(monkeypatch):
    from app.db import qdrant
    calls = []
    def missing(name):
        raise ConnectionError("unavailable or missing")
    client = SimpleNamespace(get_collection=missing, close=lambda: calls.append("closed"))
    monkeypatch.setattr(qdrant, "get_qdrant_client", lambda timeout=5: client)
    with pytest.raises(ConnectionError):
        probes.probe_qdrant()
    assert calls == ["closed"]


def test_qdrant_initialization_does_not_swallow_connection_error():
    from app.db.qdrant import init_qdrant_collection
    def unavailable():
        raise ConnectionError("offline")
    with pytest.raises(RuntimeError, match="Qdrant is unavailable") as error:
        init_qdrant_collection(client=SimpleNamespace(get_collections=unavailable))
    assert isinstance(error.value.__cause__, ConnectionError)


def test_lifespan_cancels_startup_monitor_and_export(monkeypatch):
    from app import main
    started, stopped = set(), set()
    def worker(name):
        async def run():
            started.add(name)
            try:
                await asyncio.Event().wait()
            finally:
                stopped.add(name)
        return run
    monkeypatch.setattr(main, "_run_export_worker", worker("export"))
    monkeypatch.setattr(main, "ReadinessMonitor", lambda state: SimpleNamespace(run=worker("monitor")))
    # First startup task blocks at a controlled await, without initializing data.
    async def controlled_to_thread(fn, *args, **kwargs):
        await worker("startup")()
    monkeypatch.setattr(main.asyncio, "to_thread", controlled_to_thread)
    async def scenario():
        async with main.lifespan(main.app):
            for _ in range(4):
                await asyncio.sleep(0)
            assert started == {"startup", "monitor", "export"}
        assert stopped == started
    asyncio.run(scenario())
