"""Unit tests for the persistent multiplexed SSHConnectionPool."""
from __future__ import annotations

import os
import unittest

from simple_ar.runtime.hosts import HostProfile
from simple_ar.runtime.ssh_pool import SSHConnectionPool


class _FakeChannel:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _FakeTransport:
    def __init__(self, *, active: bool = True, fail_open_once: bool = False) -> None:
        self.active = active
        self.fail_open_once = fail_open_once
        self.opened = 0

    def is_active(self) -> bool:
        return self.active

    def open_session(self, timeout: float = 15.0) -> _FakeChannel:
        self.opened += 1
        if self.fail_open_once:
            self.fail_open_once = False
            raise EOFError("stale half-open connection")
        return _FakeChannel()


class _FakeClient:
    def __init__(self, *, fail_open_once: bool = False) -> None:
        self.transport = _FakeTransport(active=True, fail_open_once=fail_open_once)
        self.closed = False

    def get_transport(self) -> _FakeTransport:
        return self.transport

    def close(self) -> None:
        self.closed = True
        self.transport.active = False


class TestSSHConnectionPool(unittest.TestCase):
    def setUp(self) -> None:
        os.environ["TEST_POOL_PW"] = "pw-v1"
        self.profile = HostProfile(
            host_id="gpu-1",
            host="10.0.0.10",
            port=2222,
            user="root",
            password_env="TEST_POOL_PW",
        )

    def tearDown(self) -> None:
        os.environ.pop("TEST_POOL_PW", None)

    def test_reuses_persistent_transport_across_channels(self) -> None:
        created: list[_FakeClient] = []

        def connector(_profile: HostProfile, _pw: str | None) -> _FakeClient:
            c = _FakeClient()
            created.append(c)
            return c

        pool = SSHConnectionPool(connector=connector, max_channels_per_host=4)
        with pool.session_channel(self.profile) as ch1:
            self.assertFalse(ch1.closed)
        with pool.session_channel(self.profile) as ch2:
            self.assertFalse(ch2.closed)
        self.assertTrue(ch1.closed)
        self.assertTrue(ch2.closed)
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].transport.opened, 2)
        pool.close_all()
        self.assertTrue(created[0].closed)
        self.assertEqual(pool.size(), 0)

    def test_password_rotation_invalidates_and_closes_old_connection(self) -> None:
        created: list[_FakeClient] = []

        def connector(_profile: HostProfile, _pw: str | None) -> _FakeClient:
            c = _FakeClient()
            created.append(c)
            return c

        pool = SSHConnectionPool(connector=connector)
        with pool.session_channel(self.profile):
            pass
        self.assertEqual(len(created), 1)
        self.assertFalse(created[0].closed)

        os.environ["TEST_POOL_PW"] = "pw-v2"
        with pool.session_channel(self.profile):
            pass
        self.assertEqual(len(created), 2)
        self.assertTrue(created[0].closed)
        self.assertFalse(created[1].closed)
        pool.close_all()

    def test_stale_cached_transport_reconnects_once_before_dispatch(self) -> None:
        created: list[_FakeClient] = []

        def connector(_profile: HostProfile, _pw: str | None) -> _FakeClient:
            c = _FakeClient()
            created.append(c)
            return c

        pool = SSHConnectionPool(connector=connector)
        with pool.session_channel(self.profile):
            pass
        # Simulate half-open stale connection failing on next open_session()
        created[0].transport.fail_open_once = True
        with pool.session_channel(self.profile) as ch:
            self.assertFalse(ch.closed)
        self.assertEqual(len(created), 2)
        self.assertTrue(created[0].closed)
        pool.close_all()

    def test_idle_ttl_evicts_expired_connections(self) -> None:
        now = [100.0]
        created: list[_FakeClient] = []

        def connector(_profile: HostProfile, _pw: str | None) -> _FakeClient:
            c = _FakeClient()
            created.append(c)
            return c

        pool = SSHConnectionPool(connector=connector, idle_ttl_sec=60.0, clock=lambda: now[0])
        with pool.session_channel(self.profile):
            pass
        now[0] = 200.0
        with pool.session_channel(self.profile):
            pass
        self.assertEqual(len(created), 2)
        self.assertTrue(created[0].closed)
        pool.close_all()


if __name__ == "__main__":
    unittest.main()
