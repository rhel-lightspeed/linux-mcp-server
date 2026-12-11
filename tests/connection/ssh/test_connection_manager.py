import asyncio
import logging

from contextlib import nullcontext
from pathlib import Path

import asyncssh
import pytest

from linux_mcp_server.audit import Event
from linux_mcp_server.connection.ssh import SSHConnectionManager
from linux_mcp_server.execution_context import ExecutionContext
from linux_mcp_server.execution_context import use_execution_context


async def test_connection_manager_singleton():
    """Test that connection manager is a singleton."""
    manager1 = SSHConnectionManager()
    manager2 = SSHConnectionManager()

    assert manager1 is manager2


async def test_take_pooled(mock_connection, mock_asyncssh_connect):
    """Test getting a new SSH connection."""
    manager = SSHConnectionManager()
    first = await manager._take_pooled("host1")
    second = await manager._take_pooled("host1")  # Called twice to verify asyncssh.connect is only be called once

    mock_asyncssh_connect.assert_called_once()
    assert first is second
    assert first.conn is mock_connection
    assert first.active == 2


async def test_take_pooled_replaces_closed_connection(mock_connection, mock_asyncssh_connect, make_connection):
    manager = SSHConnectionManager()
    await manager._take_pooled("host1")
    mock_connection.is_closed.return_value = True
    replacement = make_connection()
    mock_asyncssh_connect.return_value = replacement

    pooled = await manager._take_pooled("host1")

    assert pooled.conn is replacement
    assert pooled.active == 1
    assert list(manager._connections.values()) == [pooled]


async def test_concurrent_takes_share_one_connection(mock_connection, mock_asyncssh_connect):
    manager = SSHConnectionManager()

    async def slow_connect(**kwargs):
        await asyncio.sleep(0.01)
        return mock_connection

    mock_asyncssh_connect.side_effect = slow_connect

    first, second = await asyncio.gather(manager._take_pooled("host1"), manager._take_pooled("host1"))

    assert first is second
    assert first.active == 2
    mock_asyncssh_connect.assert_awaited_once()


async def test_cancelled_take_does_not_stop_connecting_for_others(mock_connection, mock_asyncssh_connect):
    manager = SSHConnectionManager()
    connected = asyncio.Event()

    async def slow_connect(**kwargs):
        await connected.wait()
        return mock_connection

    mock_asyncssh_connect.side_effect = slow_connect

    cancelled = asyncio.create_task(manager._take_pooled("host1"))
    waiting = asyncio.create_task(manager._take_pooled("host1"))
    await asyncio.sleep(0)
    cancelled.cancel()
    connected.set()

    with pytest.raises(asyncio.CancelledError):
        await cancelled
    pooled = await waiting

    assert pooled.conn is mock_connection
    assert pooled.active == 1
    mock_asyncssh_connect.assert_awaited_once()


async def test_failed_connection_is_retried(mock_connection, mock_asyncssh_connect):
    """Everyone waiting on a failed connection attempt gets the error; the next caller tries again."""
    manager = SSHConnectionManager()

    async def failing_connect(**kwargs):
        await asyncio.sleep(0.01)
        raise asyncssh.DisconnectError(1, "Connection refused")

    mock_asyncssh_connect.side_effect = failing_connect

    results = await asyncio.gather(manager._take_pooled("host1"), manager._take_pooled("host1"), return_exceptions=True)

    assert [type(result) for result in results] == [ConnectionError, ConnectionError]
    mock_asyncssh_connect.assert_awaited_once()

    mock_asyncssh_connect.side_effect = None
    pooled = await manager._take_pooled("host1")

    assert pooled.conn is mock_connection
    assert pooled.active == 1
    assert mock_asyncssh_connect.await_count == 2


async def test_take_pooled_user_from_config(mocker, mock_asyncssh_connect):
    mocker.patch("linux_mcp_server.connection.ssh.CONFIG.user", "bobo")

    manager = SSHConnectionManager()
    await manager._take_pooled("host1")

    assert mock_asyncssh_connect.call_args.kwargs.get("username") == "bobo"


async def test_take_pooled_enables_keepalive(mocker, mock_asyncssh_connect):
    mocker.patch("linux_mcp_server.connection.ssh.CONFIG.ssh_keepalive_interval", 7)

    await SSHConnectionManager()._take_pooled("host1")

    assert mock_asyncssh_connect.call_args.kwargs["keepalive_interval"] == 7


async def test_take_pooled_different_hosts(mocker, mock_asyncssh_connect):
    """Test that different hosts get different connections."""

    manager = SSHConnectionManager()

    mock_conn1 = mocker.AsyncMock(asyncssh.SSHClientConnection, return_value=False)
    mock_conn1.get_extra_info.return_value = "testuser"
    mock_conn2 = mocker.AsyncMock(asyncssh.SSHClientConnection, return_value=False)
    mock_conn2.get_extra_info.return_value = "testuser"

    async def async_connect(*args, **kwargs):
        return mock_conn1 if kwargs.get("host") == "host1" else mock_conn2

    mock_asyncssh_connect.side_effect = async_connect

    conn1 = (await manager._take_pooled("host1")).conn
    conn2 = (await manager._take_pooled("host2")).conn

    assert conn1 is not conn2


async def test_execute_remote_success(mocker, mock_asyncssh_connect, mock_connection):
    """Test successful remote command execution."""
    manager = SSHConnectionManager()

    returncode, stdout, stderr = await manager.execute_remote(["/bin/ls", "-la"], "testhost")

    assert returncode == 0
    assert stdout == "remote output"
    assert stderr == ""
    assert mock_connection.run.call_count == 1


async def test_execute_remote_command_failure(mocker, mock_connection):
    """Test remote command that returns non-zero exit code."""
    manager = SSHConnectionManager()

    mock_connection.run.side_effect = asyncssh.Error(1, "Raised intentionally")

    with pytest.raises(ConnectionError, match="Raised intentionally"):
        await manager.execute_remote(["/invalid_command"], "testhost")


async def test_execute_remote_connection_lost_while_running(mock_connection, caplog):
    """A command cut off by a lost connection reports no exit status; that must not look like success."""
    manager = SSHConnectionManager()
    mock_connection.run.return_value = asyncssh.SSHCompletedProcess(exit_status=None, stdout="", stderr="")

    with caplog.at_level(logging.INFO), pytest.raises(ConnectionError, match="lost before the command finished"):
        await manager.execute_remote(["/usr/bin/sleep", "500"], "testhost")

    (record,) = [r for r in caplog.records if getattr(r, "audit_event", None) == Event.COMMAND_COMPLETE]
    assert record.status == "error"
    assert "testuser@testhost" in record.error


async def test_execute_remote_connection_failure(mocker, mock_asyncssh_connect):
    """Test handling of SSH connection failures."""
    manager = SSHConnectionManager()

    mock_asyncssh_connect.side_effect = asyncssh.DisconnectError(1, "Connection refused")

    with pytest.raises(ConnectionError, match="Failed to connect"):
        await manager.execute_remote(["ls"], "unreachable")


async def test_execute_remote_authentication_failure(mocker, mock_asyncssh_connect):
    """Test handling of authentication failures."""
    manager = SSHConnectionManager()

    mock_asyncssh_connect.side_effect = asyncssh.PermissionDenied("Auth failed")

    with pytest.raises(ConnectionError, match="Authentication failed"):
        await manager.execute_remote(["ls"], "testhost")


async def test_execute_remote_uses_discovered_key(mocker, mock_asyncssh_connect):
    """Test that remote execution uses discovered SSH key."""
    manager = SSHConnectionManager()
    manager._ssh_key = "/home/user/.ssh/id_ed25519"

    await manager.execute_remote(["ls"], "testhost")

    call_kwargs = mock_asyncssh_connect.call_args.kwargs

    assert call_kwargs.get("client_keys") == ["/home/user/.ssh/id_ed25519"]


@pytest.mark.parametrize("fails", [False, True])
async def test_execute_remote_holds_connection_only_while_running(mock_connection, fails):
    """The connection is in use for the whole command, and handed back however the command ends."""
    manager = SSHConnectionManager()

    async def run(*args, **kwargs):
        (pooled,) = manager._connections.values()
        assert pooled.active == 1
        if fails:
            raise asyncssh.Error(1, "Raised intentionally")
        return asyncssh.SSHCompletedProcess(exit_status=0, stdout="", stderr="")

    mock_connection.run.side_effect = run

    with pytest.raises(ConnectionError) if fails else nullcontext():
        await manager.execute_remote(["/bin/true"], "host1")

    (pooled,) = manager._connections.values()
    assert pooled.active == 0
    assert pooled.idle_timer is not None


async def test_close_connections(mocker, mock_asyncssh_connect):
    """Test closing all connections."""
    manager = SSHConnectionManager()

    mock_conn1 = mocker.AsyncMock(asyncssh.SSHClientConnection, return_value=False, wait_closed=mocker.AsyncMock())
    mock_conn1.get_extra_info.return_value = "testuser"
    mock_conn2 = mocker.AsyncMock(asyncssh.SSHClientConnection, return_value=False, wait_closed=mocker.AsyncMock())
    mock_conn2.get_extra_info.return_value = "testuser"

    async def async_connect(*args, **kwargs):
        return mock_conn1 if kwargs.get("host") == "host1" else mock_conn2

    mock_asyncssh_connect.side_effect = async_connect

    await manager._take_pooled("host1")
    await manager._take_pooled("host2")
    await manager.close_all()

    assert mock_conn1.close.call_count == 1
    assert mock_conn2.close.call_count == 1
    assert len(manager._connections) == 0


async def test_take_pooled_uses_custom_ssh_key_from_context(mocker, mock_asyncssh_connect):
    """Test _take_pooled reads ssh_key_path from ExecutionContext."""
    mocker.patch("linux_mcp_server.connection.ssh.CONFIG.user", "defaultuser")

    manager = SSHConnectionManager()
    manager._ssh_key = "/default/.ssh/id_rsa"

    context = ExecutionContext(ssh_key_path=Path("/custom/.ssh/custom_key"))

    with use_execution_context(context):
        await manager._take_pooled("testhost")

    call_kwargs = mock_asyncssh_connect.call_args.kwargs
    assert call_kwargs.get("client_keys") == ["/custom/.ssh/custom_key"]


async def test_take_pooled_uses_custom_username_from_context(mocker, mock_asyncssh_connect):
    """Test _take_pooled reads ssh_key_user from ExecutionContext."""
    mocker.patch("linux_mcp_server.connection.ssh.CONFIG.user", "defaultuser")

    manager = SSHConnectionManager()

    context = ExecutionContext(ssh_key_user="customuser")

    with use_execution_context(context):
        await manager._take_pooled("testhost")

    call_kwargs = mock_asyncssh_connect.call_args.kwargs
    assert call_kwargs.get("username") == "customuser"


async def test_pooled_connection_logs_success_once(mocker, mock_connection, mock_asyncssh_connect, caplog):
    manager = SSHConnectionManager()
    mocker.patch.object(manager, "_ssh_key", "/example/key")

    with caplog.at_level(logging.INFO):
        await manager._take_pooled("pooled-host")
        await manager._take_pooled("pooled-host")

    events = [r for r in caplog.records if getattr(r, "audit_event", None) == Event.SSH_CONNECT]
    assert len(events) == 1
    assert events[0].username == "testuser"
    assert events[0].key_path == "/example/key"
    assert events[0].reused is False
    mock_asyncssh_connect.assert_awaited_once()


IDLE_TIMEOUT = 0.05


@pytest.fixture
async def idle_timeout(mocker):
    """Close pooled connections after IDLE_TIMEOUT seconds unused.

    Fails the test if an idle timer callback raises, which asyncio would otherwise only log.
    """
    mocker.patch("linux_mcp_server.connection.ssh.CONFIG.ssh_idle_timeout", IDLE_TIMEOUT)
    errors = []
    asyncio.get_running_loop().set_exception_handler(lambda loop, context: errors.append(context))

    yield

    assert errors == []


async def wait_past_idle_timeout():
    await asyncio.sleep(IDLE_TIMEOUT * 2)


async def test_idle_connection_is_closed_and_replaced(
    idle_timeout, ssh_manager, mock_asyncssh_connect, mock_connection
):
    ssh_manager._release_pooled(await ssh_manager._take_pooled("host1"))
    mock_connection.close.assert_not_called()

    await wait_past_idle_timeout()

    mock_connection.close.assert_called_once_with()
    assert ssh_manager._connections == {}

    await ssh_manager._take_pooled("host1")
    assert mock_asyncssh_connect.await_count == 2


async def test_connection_in_use_is_not_closed_when_idle(
    idle_timeout, ssh_manager, mock_asyncssh_connect, mock_connection
):
    ssh_manager._release_pooled(await ssh_manager._take_pooled("host1"))  # Starts the idle countdown
    pooled = await ssh_manager._take_pooled("host1")
    await wait_past_idle_timeout()

    mock_connection.close.assert_not_called()

    # The countdown restarts once the last user hands the connection back
    second = await ssh_manager._take_pooled("host1")
    ssh_manager._release_pooled(pooled)
    await wait_past_idle_timeout()

    mock_connection.close.assert_not_called()

    ssh_manager._release_pooled(second)
    await wait_past_idle_timeout()

    mock_connection.close.assert_called_once_with()
    assert ssh_manager._connections == {}


async def test_replaced_connection_does_not_close_its_replacement(
    idle_timeout, ssh_manager, mock_asyncssh_connect, mock_connection, make_connection
):
    """A connection that dies while in use is replaced; handing it back must not touch the replacement."""
    dead = await ssh_manager._take_pooled("host1")
    mock_connection.is_closed.return_value = True
    replacement = make_connection()
    mock_asyncssh_connect.return_value = replacement
    current = await ssh_manager._take_pooled("host1")

    ssh_manager._release_pooled(dead)
    await wait_past_idle_timeout()

    assert list(ssh_manager._connections.values()) == [current]

    ssh_manager._release_pooled(current)
    await wait_past_idle_timeout()

    mock_connection.close.assert_not_called()
    replacement.close.assert_called_once_with()
    assert ssh_manager._connections == {}


async def test_idle_connection_that_died_is_replaced(
    idle_timeout, ssh_manager, mock_asyncssh_connect, mock_connection, make_connection
):
    """The idle countdown of a connection replaced because it died must not close its replacement."""
    ssh_manager._release_pooled(await ssh_manager._take_pooled("host1"))  # Starts the idle countdown
    mock_connection.is_closed.return_value = True
    replacement = make_connection()
    mock_asyncssh_connect.return_value = replacement

    current = await ssh_manager._take_pooled("host1")
    await wait_past_idle_timeout()

    mock_connection.close.assert_not_called()
    assert list(ssh_manager._connections.values()) == [current]

    ssh_manager._release_pooled(current)
    await wait_past_idle_timeout()

    replacement.close.assert_called_once_with()


async def test_close_all_cancels_idle_timers(idle_timeout, ssh_manager, mock_asyncssh_connect, mock_connection):
    ssh_manager._release_pooled(await ssh_manager._take_pooled("host1"))

    await ssh_manager.close_all()
    await wait_past_idle_timeout()

    mock_connection.close.assert_called_once_with()


async def test_idle_connection_still_opening_is_abandoned(
    idle_timeout, ssh_manager, mock_asyncssh_connect, mock_connection
):
    """If everyone waiting for a connection gives up and it is still opening when idle, opening it is abandoned."""
    connect_cancelled = asyncio.Event()

    async def hanging_connect(**kwargs):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            connect_cancelled.set()
            raise

    mock_asyncssh_connect.side_effect = hanging_connect
    waiting = asyncio.create_task(ssh_manager._take_pooled("host1"))
    await asyncio.sleep(0)
    waiting.cancel()
    await wait_past_idle_timeout()

    assert connect_cancelled.is_set()
    assert ssh_manager._connections == {}

    mock_asyncssh_connect.side_effect = None
    pooled = await ssh_manager._take_pooled("host1")
    assert pooled.conn is mock_connection


async def test_failed_connection_is_dropped_when_idle(idle_timeout, ssh_manager, mock_asyncssh_connect):
    mock_asyncssh_connect.side_effect = asyncssh.DisconnectError(1, "Connection refused")
    with pytest.raises(ConnectionError):
        await ssh_manager._take_pooled("host1")

    await wait_past_idle_timeout()

    assert ssh_manager._connections == {}
