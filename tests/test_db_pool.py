"""The get_db() connection pool: reuse, rollback, reset and exhaustion."""

from __future__ import annotations

import pytest

from app import database


class _FakeConnection:
    def __init__(self, name: str = "conn", fail_rollback: bool = False, fail_commit: bool = False):
        self.name = name
        self.closed = 0
        self.commits = 0
        self.rollbacks = 0
        self.close_calls = 0
        self._fail_rollback = fail_rollback
        self._fail_commit = fail_commit

    def cursor(self):
        return object()

    def commit(self):
        self.commits += 1
        if self._fail_commit:
            raise RuntimeError("commit failed")

    def rollback(self):
        self.rollbacks += 1
        if self._fail_rollback:
            raise RuntimeError("rollback failed")

    def close(self):
        self.closed = 1
        self.close_calls += 1


def _fresh_pool(monkeypatch, max_connections: int = 2, timeout: float = 0.2) -> database._ConnectionPool:
    pool = database._ConnectionPool(max_connections=max_connections, timeout=timeout)
    monkeypatch.setattr(database, "_connection_pool", pool)
    return pool


@pytest.mark.unit
def test_sequential_connections_are_reused(monkeypatch):
    _fresh_pool(monkeypatch)
    created: list[_FakeConnection] = []

    def _factory():
        conn = _FakeConnection(f"conn-{len(created) + 1}")
        created.append(conn)
        return conn

    monkeypatch.setattr(database, "get_db_connection", _factory)

    with database.get_db() as first:
        first_id = id(first)
    with database.get_db() as second:
        assert id(second) == first_id

    assert len(created) == 1
    assert created[0].commits == 2
    assert created[0].close_calls == 0


@pytest.mark.unit
def test_exception_rolls_back_and_returns_the_connection(monkeypatch):
    _fresh_pool(monkeypatch)
    created: list[_FakeConnection] = []

    def _factory():
        conn = _FakeConnection(f"conn-{len(created) + 1}")
        created.append(conn)
        return conn

    monkeypatch.setattr(database, "get_db_connection", _factory)

    with pytest.raises(ValueError), database.get_db() as conn:
        assert conn is created[0]
        raise ValueError("boom")

    assert created[0].rollbacks == 1
    assert created[0].close_calls == 0
    with database.get_db():
        pass
    assert len(created) == 1
    assert created[0].commits == 1


@pytest.mark.unit
def test_nested_get_db_uses_a_second_connection(monkeypatch):
    _fresh_pool(monkeypatch, max_connections=2)
    created: list[_FakeConnection] = []

    def _factory():
        conn = _FakeConnection(f"conn-{len(created) + 1}")
        created.append(conn)
        return conn

    monkeypatch.setattr(database, "get_db_connection", _factory)

    with database.get_db() as outer, database.get_db() as inner:
        assert inner is not outer
    assert len(created) == 2
    assert all(conn.commits == 1 for conn in created)


@pytest.mark.unit
def test_broken_rollback_discards_the_connection(monkeypatch):
    _fresh_pool(monkeypatch)
    created: list[_FakeConnection] = []

    def _factory():
        conn = _FakeConnection(f"conn-{len(created) + 1}", fail_rollback=(len(created) == 0))
        created.append(conn)
        return conn

    monkeypatch.setattr(database, "get_db_connection", _factory)

    with pytest.raises(RuntimeError), database.get_db():
        raise RuntimeError("query failed")

    assert created[0].close_calls == 1
    assert created[0].closed == 1

    with database.get_db() as conn:
        assert conn is created[1]
    assert len(created) == 2


@pytest.mark.unit
def test_commit_failure_rolls_back(monkeypatch):
    _fresh_pool(monkeypatch)
    created: list[_FakeConnection] = []

    def _factory():
        conn = _FakeConnection(f"conn-{len(created) + 1}", fail_commit=(len(created) == 0))
        created.append(conn)
        return conn

    monkeypatch.setattr(database, "get_db_connection", _factory)

    with pytest.raises(RuntimeError, match="commit failed"), database.get_db():
        pass

    assert created[0].rollbacks >= 1


@pytest.mark.unit
def test_closed_connection_is_not_returned_to_the_pool(monkeypatch):
    _fresh_pool(monkeypatch)
    created: list[_FakeConnection] = []

    def _factory():
        conn = _FakeConnection(f"conn-{len(created) + 1}")
        created.append(conn)
        return conn

    monkeypatch.setattr(database, "get_db_connection", _factory)

    with database.get_db() as conn:
        conn.closed = 1
    with database.get_db() as conn:
        assert conn is created[1]
    assert len(created) == 2


@pytest.mark.unit
def test_a_new_creator_discards_connections_from_an_old_one(monkeypatch):
    """Tests patch get_db_connection per app; stale mock connections must go."""
    _fresh_pool(monkeypatch)
    first: list[_FakeConnection] = []

    def _first_factory():
        conn = _FakeConnection("first")
        first.append(conn)
        return conn

    monkeypatch.setattr(database, "get_db_connection", _first_factory)
    with database.get_db() as conn:
        assert conn is first[0]

    second: list[_FakeConnection] = []

    def _second_factory():
        conn = _FakeConnection("second")
        second.append(conn)
        return conn

    monkeypatch.setattr(database, "get_db_connection", _second_factory)
    with database.get_db() as conn:
        assert conn is second[0]
    assert first[0].close_calls == 1


@pytest.mark.unit
def test_pool_exhaustion_raises_after_timeout(monkeypatch):
    _fresh_pool(monkeypatch, max_connections=1, timeout=0.05)
    created: list[_FakeConnection] = []

    def _factory():
        conn = _FakeConnection(f"conn-{len(created) + 1}")
        created.append(conn)
        return conn

    monkeypatch.setattr(database, "get_db_connection", _factory)

    pool = database._connection_pool
    first = pool.acquire()
    try:
        with pytest.raises(RuntimeError, match="exhausted"):
            pool.acquire()
    finally:
        pool.release(first)
    assert len(created) == 1
