"""Tests for ShipyardNeoBooter — readiness gate, shutdown cleanup, and rebuild recovery."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

# ═══════════════════════════════════════════════════════════════
# _wait_until_ready
# ═══════════════════════════════════════════════════════════════


def _make_sandbox_mock(statuses: list[str], *, delete_side_effect=None):
    """Build a sandbox mock that returns *statuses* in order on refresh().

    After the list is exhausted subsequent refresh() calls return the last status.
    """
    call_count = 0

    async def _refresh():
        nonlocal call_count
        idx = min(call_count, len(statuses) - 1)
        call_count += 1
        s = statuses[idx]
        sandbox.status = SimpleNamespace(value=s)

    sandbox = SimpleNamespace(
        id="sandbox-test-1",
        profile="python-default",
        status=SimpleNamespace(value=statuses[0]),
        refresh=_refresh,
        delete=AsyncMock(side_effect=delete_side_effect),
    )
    return sandbox


class TestWaitUntilReady:
    def _make_booter(self):
        from astrbot.core.astr_agent_runtime.computer.booters.shipyard_neo import (
            ShipyardNeoBooter,
        )

        return ShipyardNeoBooter(
            endpoint_url="http://localhost:8114",
            access_token="sk-bay-test",
        )

    @pytest.mark.asyncio
    async def test_already_ready_returns_immediately(self):
        """Sandbox is READY on first poll → instant return (warm hit)."""
        booter = self._make_booter()
        sandbox = _make_sandbox_mock(["ready"])

        await booter._wait_until_ready(sandbox)

        sandbox.delete.assert_not_called()

    @pytest.mark.asyncio
    async def test_failed_deletes_and_raises(self):
        """Sandbox reaches FAILED → delete called → RuntimeError raised."""
        booter = self._make_booter()
        sandbox = _make_sandbox_mock(["starting", "failed"])

        with pytest.raises(RuntimeError, match="terminal state"):
            await booter._wait_until_ready(sandbox)

        sandbox.delete.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_expired_deletes_and_raises(self):
        """Sandbox reaches EXPIRED → delete called → RuntimeError raised."""
        booter = self._make_booter()
        sandbox = _make_sandbox_mock(["starting", "expired"])

        with pytest.raises(RuntimeError, match="terminal state"):
            await booter._wait_until_ready(sandbox)

        sandbox.delete.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_timeout_deletes_and_raises(self):
        """Sandbox never reaches READY → delete called → TimeoutError raised."""
        booter = self._make_booter()
        # Return 'idle' every time to simulate a stuck sandbox
        sandbox = _make_sandbox_mock(["idle"])

        # Override the deadline so we don't actually sleep 180s
        original_time = asyncio.get_running_loop().time

        call_idx = 0

        def _fake_time():
            nonlocal call_idx
            # After one tick, jump past the deadline
            if call_idx == 0:
                call_idx += 1
                return original_time()
            # Return a value beyond the 180s timeout
            return original_time() + 200

        with patch(
            "astrbot.core.astr_agent_runtime.computer.booters.shipyard_neo.asyncio.get_running_loop"
        ) as mock_loop:
            mock_loop.return_value.time = _fake_time

            with pytest.raises(TimeoutError, match="did not become ready"):
                await booter._wait_until_ready(sandbox)

        sandbox.delete.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_delete_failure_during_cleanup_is_safe(self):
        """If sandbox.delete() itself throws, the original error is still raised."""
        booter = self._make_booter()
        sandbox = _make_sandbox_mock(
            ["failed"],
            delete_side_effect=RuntimeError("Bay unreachable"),
        )

        with pytest.raises(RuntimeError, match="terminal state"):
            await booter._wait_until_ready(sandbox)

        sandbox.delete.assert_awaited_once()


# ═══════════════════════════════════════════════════════════════
# shutdown
# ═══════════════════════════════════════════════════════════════


class TestShutdown:
    def _make_booter(self):
        from astrbot.core.astr_agent_runtime.computer.booters.shipyard_neo import (
            ShipyardNeoBooter,
        )

        return ShipyardNeoBooter(
            endpoint_url="http://localhost:8114",
            access_token="sk-bay-test",
        )

    @pytest.mark.asyncio
    async def test_delete_sandbox_true_calls_delete(self):
        """delete_sandbox=True → sandbox.delete() called, then client closed."""
        booter = self._make_booter()
        sandbox = SimpleNamespace(
            id="sandbox-test-1",
            delete=AsyncMock(),
        )
        client = SimpleNamespace(
            __aexit__=AsyncMock(),
        )
        booter._sandbox = sandbox  # type: ignore[assignment]
        booter._client = client  # type: ignore[assignment]

        await booter.shutdown(delete_sandbox=True)

        sandbox.delete.assert_awaited_once()
        client.__aexit__.assert_awaited_once()
        assert booter._client is None
        assert booter._sandbox is None

    @pytest.mark.asyncio
    async def test_delete_sandbox_false_does_not_call_delete(self):
        """delete_sandbox=False (default) → sandbox.delete() NOT called."""
        booter = self._make_booter()
        sandbox = SimpleNamespace(
            id="sandbox-test-1",
            delete=AsyncMock(),
        )
        client = SimpleNamespace(
            __aexit__=AsyncMock(),
        )
        booter._sandbox = sandbox  # type: ignore[assignment]
        booter._client = client  # type: ignore[assignment]

        await booter.shutdown()  # default delete_sandbox=False

        sandbox.delete.assert_not_called()
        client.__aexit__.assert_awaited_once()
        assert booter._client is None
        assert booter._sandbox is None

    @pytest.mark.asyncio
    async def test_delete_failure_still_closes_client(self):
        """If sandbox.delete() throws, HTTP client is still torn down."""
        booter = self._make_booter()
        sandbox = SimpleNamespace(
            id="sandbox-test-1",
            delete=AsyncMock(side_effect=RuntimeError("Bay gone")),
        )
        client = SimpleNamespace(
            __aexit__=AsyncMock(),
        )
        booter._sandbox = sandbox  # type: ignore[assignment]
        booter._client = client  # type: ignore[assignment]

        # Should not raise — delete failure is logged but swallowed
        await booter.shutdown(delete_sandbox=True)

        sandbox.delete.assert_awaited_once()
        client.__aexit__.assert_awaited_once()
        assert booter._client is None
        assert booter._sandbox is None

    @pytest.mark.asyncio
    async def test_no_client_is_noop(self):
        """shutdown() on an uninitialised booter is a no-op."""
        booter = self._make_booter()
        # _client is None by default
        await booter.shutdown(delete_sandbox=True)
        # No exception → ok


# ═══════════════════════════════════════════════════════════════
# get_booter rebuild path
# ═══════════════════════════════════════════════════════════════


class TestGetBooterRebuild:
    """Verify that stale ShipyardNeoBooter instances are cleaned up on rebuild."""

    def _make_fake_context(self, booter_type: str = "shipyard_neo"):
        """Build a context-like object for get_booter()."""
        _cfg = {
            "provider_settings": {
                "computer_use_runtime": "sandbox",
                "sandbox": {
                    "booter": booter_type,
                    "shipyard_neo_endpoint": "http://bay:8114",
                    "shipyard_neo_access_token": "sk-test",
                    "shipyard_neo_ttl": 3600,
                    "shipyard_neo_profile": "python-default",
                },
            }
        }
        return SimpleNamespace(
            get_config=lambda umo=None: _cfg,
        )

    @pytest.mark.asyncio
    async def test_stale_neo_booter_calls_shutdown_with_delete(self, monkeypatch):
        """A stale ShipyardNeoBooter gets shutdown(delete_sandbox=True) on eviction."""
        from astrbot.core.astr_agent_runtime.computer import computer_client
        from astrbot.core.astr_agent_runtime.computer.booters.shipyard_neo import (
            ShipyardNeoBooter,
        )

        ctx = self._make_fake_context()

        stale = ShipyardNeoBooter(
            endpoint_url="http://bay:8114", access_token="sk-test"
        )
        stale._sandbox = SimpleNamespace(id="stale-sandbox")  # type: ignore[assignment]
        stale._client = SimpleNamespace(__aexit__=AsyncMock())  # type: ignore[assignment]
        gone = RuntimeError("sandbox gone")
        gone.status_code = 404  # type: ignore[attr-defined]
        stale._sandbox.refresh = AsyncMock(side_effect=gone)  # type: ignore[union-attr]
        # available() will return False because Bay returned 404
        stale.shutdown = AsyncMock()

        monkeypatch.setitem(computer_client.session_booter, "session-1", stale)

        from astrbot.core.astr_agent_runtime.computer.computer_client import get_booter

        # get_booter should evict stale and rebuild.
        # We need to mock the entire rebuild path so it doesn't actually
        # try to connect to Bay.
        async def _fake_boot(_self, _sid):
            _self._sandbox = SimpleNamespace(  # type: ignore[assignment]
                id="new-sandbox",
                refresh=AsyncMock(),
                status=SimpleNamespace(value="ready"),
                capabilities=["python", "shell", "filesystem"],
            )
            _self._client = SimpleNamespace()  # type: ignore[assignment]
            _self._shell = SimpleNamespace()  # type: ignore[assignment]
            _self._fs = SimpleNamespace()  # type: ignore[assignment]
            _self._python = SimpleNamespace()  # type: ignore[assignment]

        with (
            patch.object(ShipyardNeoBooter, "boot", _fake_boot),
            patch(
                "astrbot.core.astr_agent_runtime.computer.computer_client._sync_skills_to_sandbox",
                AsyncMock(),
            ),
        ):
            await get_booter(ctx, "session-1")

        stale.shutdown.assert_awaited_once_with(delete_sandbox=True)
        # Old entry should be replaced
        new_booter = computer_client.session_booter.get("session-1")
        assert new_booter is not None
        assert new_booter is not stale

    @pytest.mark.asyncio
    async def test_stale_non_neo_booter_calls_plain_shutdown(self, monkeypatch):
        """Non-neo booter (e.g. shipyard) → plain shutdown() without delete_sandbox."""
        from astrbot.core.astr_agent_runtime.computer import computer_client

        ctx = self._make_fake_context(booter_type="shipyard")

        stale = SimpleNamespace(shutdown=AsyncMock())
        stale.available = AsyncMock(return_value=False)

        monkeypatch.setitem(computer_client.session_booter, "session-1", stale)

        # Patch ShipyardBooter entirely to skip its __init__ validation
        class _FakeShipyardBooter:
            def __init__(self, **kwargs):
                pass

            async def boot(self, _sid):
                self._sandbox = SimpleNamespace(  # type: ignore[assignment]
                    refresh=AsyncMock(),
                    status=SimpleNamespace(value="ready"),
                )
                self._shell = SimpleNamespace()  # type: ignore[assignment]
                self._fs = SimpleNamespace()  # type: ignore[assignment]
                self._python = SimpleNamespace()  # type: ignore[assignment]

            async def shutdown(self, **kwargs):
                pass

        with (
            patch(
                "astrbot.core.astr_agent_runtime.computer.booters.shipyard.ShipyardBooter",
                _FakeShipyardBooter,
            ),
            patch(
                "astrbot.core.astr_agent_runtime.computer.computer_client._sync_skills_to_sandbox",
                AsyncMock(),
            ),
        ):
            from astrbot.core.astr_agent_runtime.computer.computer_client import (
                get_booter,
            )

            await get_booter(ctx, "session-1")

        stale.shutdown.assert_awaited_once()
        # No delete_sandbox kwarg for non-neo booters
        call_kwargs = stale.shutdown.call_args.kwargs
        assert call_kwargs == {}


class TestPersistentNeoWorkspace:
    @pytest.mark.asyncio
    async def test_persist_reuse_heal_and_reset(self, monkeypatch):
        from astrbot.core.astr_agent_runtime.computer import computer_client
        from astrbot.core.astr_agent_runtime.computer.booters import shipyard_neo as mod

        store: dict[tuple[str, str], object] = {}
        for name, fn in (
            ("session_get", lambda u, k, d=None: store.get((u, k), d)),
            ("session_put", lambda u, k, v: store.__setitem__((u, k), dict(v))),
            ("session_remove", lambda u, k: store.pop((u, k), None)),
        ):
            monkeypatch.setattr(mod.sp, name, AsyncMock(side_effect=fn))

        sandboxes: dict[str, SimpleNamespace] = {}
        cargos: set[str] = set()
        seq = [0, 0]

        def _err(code: int) -> Exception:
            e = RuntimeError(f"http {code}")
            e.status_code = code  # type: ignore[attr-defined]
            return e

        class _FakeBay:
            def __init__(self, **_):
                self._http = SimpleNamespace(post=self._post)
                self.cargos = SimpleNamespace(delete=self._del_cargo)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_):
                pass

            async def _post(self, path, *, json=None):
                assert path == "/v1/cargos" and isinstance(json, dict)
                seq[0] += 1
                cid = f"ws-{seq[0]}"
                cargos.add(cid)
                return {"id": cid}

            async def _del_cargo(self, cid):
                if cid not in cargos:
                    raise _err(404)
                cargos.remove(cid)

            async def create_sandbox(self, *, profile, ttl, cargo_id=None):
                if cargo_id and cargo_id not in cargos:
                    raise _err(404)
                seq[1] += 1
                sb = _make_sandbox_mock(["ready"])
                sb.id, sb.profile, sb.cargo_id = f"sb-{seq[1]}", profile, cargo_id
                sb.capabilities = ["python", "shell", "filesystem"]
                sb.shell = SimpleNamespace(
                    exec=AsyncMock(return_value={"success": True, "exit_code": 0})
                )
                sandboxes[sb.id] = sb
                return sb

            async def get_sandbox(self, sid):
                if sid not in sandboxes:
                    raise _err(404)
                return sandboxes[sid]

        monkeypatch.setattr(mod, "BayClient", _FakeBay)

        async def _boot():
            b = mod.ShipyardNeoBooter(
                "http://bay:8114",
                "sk-test",
                profile="python-default",
                workspace_key="u1",
            )
            await b.boot("ignored")
            return b

        # 1. Create -> 2. Reuse idle without refresh -> 3. Reattach cargo -> 4. Heal 404 -> 5. Reset
        b1 = await _boot()
        assert (b1.cargo_id, b1.sandbox.id) == ("ws-1", "sb-1")
        sandboxes["sb-1"].status = SimpleNamespace(value="idle")
        sandboxes["sb-1"].refresh = AsyncMock(side_effect=AssertionError("idle polled"))
        assert (await _boot()).sandbox.id == "sb-1"
        sandboxes.pop("sb-1")
        b3 = await _boot()
        assert (b3.cargo_id, b3.sandbox.id) == ("ws-1", "sb-2")
        sandboxes.pop("sb-2")
        cargos.clear()
        b4 = await _boot()
        assert (b4.cargo_id, b4.sandbox.id) == ("ws-2", "sb-3")

        b4.shutdown = AsyncMock()
        monkeypatch.setitem(computer_client.session_booter, "u1", b4)
        had_any, cid = await computer_client.reset_session_sandbox(
            TestGetBooterRebuild()._make_fake_context(), "u1"
        )
        assert (had_any, cid) == (True, "ws-2")
        assert "u1" not in computer_client.session_booter and not cargos and not store

    @pytest.mark.asyncio
    async def test_path_normalization_and_sandbox_command(self):
        from astrbot.builtin_stars.builtin_commands.commands.sandbox import (
            SandboxCommand,
        )
        from astrbot.builtin_stars.builtin_commands.main import Main
        from astrbot.core.astr_agent_runtime.computer.booters.shipyard_neo import (
            _normalize_neo_path,
        )
        from astrbot.core.star.filter.command import CommandFilter

        assert _normalize_neo_path("/workspace/a.txt") == "a.txt"
        assert _normalize_neo_path("/workspace") == "."
        assert _normalize_neo_path("workspace/a.txt") == "workspace/a.txt"
        assert _normalize_neo_path("/report.csv").lstrip("/") == "report.csv"

        cf = CommandFilter("sandbox", handler_md=SimpleNamespace(handler=Main.sandbox))
        assert cf.validate_and_convert_params([], cf.handler_params) == {"action": ""}
        assert cf.validate_and_convert_params(
            ["reset", "extra"], cf.handler_params
        ) == {"action": "reset extra"}

        replies, state = [], ["none", False]
        ev = SimpleNamespace(
            unified_msg_origin="u1",
            is_admin=lambda: state[1],
            set_result=lambda r: replies.append(r.get_plain_text()),
        )
        ctx = SimpleNamespace(
            get_config=lambda umo=None: {
                "provider_settings": {
                    "computer_use_runtime": state[0],
                    "computer_use_require_admin": True,
                }
            },
            get_locale=AsyncMock(return_value="zh-CN"),
        )
        cmd = SandboxCommand(ctx)
        await cmd.sandbox(ev, "")
        assert "未启用沙盒" in replies[-1]
        state[0] = "sandbox"
        await cmd.sandbox(ev, "reset")
        assert "管理员" in replies[-1]
        state[1] = True
        await cmd.sandbox(ev, "reset extra")
        assert "用法" in replies[-1]
