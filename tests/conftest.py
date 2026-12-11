import logging
import os

from collections.abc import Iterator
from contextlib import AsyncExitStack
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo


# Register script tools on the in-process MCP instance used by ``mcp_client``.
# Default CLI/config is FIXED-only; tests need validate_script / run_script / etc.
os.environ.setdefault("LINUX_MCP_TOOLSET", "both")
os.environ.setdefault("LINUX_MCP_GATEKEEPER__MODEL", "gemini-2.5-flash")
os.environ.setdefault("LINUX_MCP_GATEKEEPER__PROVIDER", "gemini")

# The default host mode depends on the platform and on whether we're in a container,
# so pin it: tests that care about a mode set it themselves, and the rest should not
# behave differently depending on where the suite runs.
os.environ["LINUX_MCP_HOST_MODE"] = "any"

import asyncssh
import pytest

from fastmcp.client import Client
from mcp.types import Implementation
from mcp.types import InitializeRequest
from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field

from linux_mcp_server.config import CONFIG
from linux_mcp_server.config import Toolset
from linux_mcp_server.connection.ssh import SSHConnectionManager
from linux_mcp_server.server import mcp


@pytest.fixture(autouse=True)
def ssh_manager(mocker) -> SSHConnectionManager:
    """Give each test a fresh SSHConnectionManager, so connections pooled in one test never reach another."""
    mocker.patch.object(SSHConnectionManager, "_instance", None)
    manager = SSHConnectionManager()
    mocker.patch("linux_mcp_server.connection.ssh._connection_manager", manager)
    return manager


@pytest.fixture
def make_connection(mocker):
    """Factory for mock SSH connections: open, logged in as testuser, with commands succeeding."""

    def make():
        conn = mocker.Mock(spec=asyncssh.SSHClientConnection)
        conn.is_closed.return_value = False
        conn.get_extra_info.return_value = "testuser"
        conn.run.return_value = asyncssh.SSHCompletedProcess(exit_status=0, stdout="remote output", stderr="")
        return conn

    return make


@pytest.fixture
def mock_connection(make_connection):
    """The connection that mock_asyncssh_connect connects to."""
    return make_connection()


@pytest.fixture(autouse=True)
def mock_asyncssh_connect(mocker, mock_connection):
    """Patch asyncssh.connect to connect to mock_connection, so that no test ever opens a real SSH connection."""
    # asyncssh.connect returns an awaitable without being a coroutine function, so autospec would not
    # make the mock awaitable.
    return mocker.patch("asyncssh.connect", mocker.AsyncMock(spec=asyncssh.connect, return_value=mock_connection))


@pytest.fixture
def isolated_logging() -> Iterator[None]:
    """Keep application logging setup from replacing pytest's logging state."""
    names = (
        "",
        "linux_mcp_server",
        "fastmcp",
        "uvicorn",
        "uvicorn.error",
        "uvicorn.access",
        "uvicorn.asgi",
    )
    loggers = [logging.getLogger(name) for name in names]
    saved = [(logger, logger.handlers[:], logger.level, logger.propagate) for logger in loggers]
    for logger in loggers:
        logger.handlers = []
    try:
        yield
    finally:
        for logger, handlers, level, propagate in saved:
            for handler in logger.handlers:
                handler.close()
            logger.handlers = handlers
            logger.setLevel(level)
            logger.propagate = propagate


@contextmanager
def _with_mcp_app_client():
    """Context manager that runs the body so that the first created FastMCP client
    in the body will have extended capabilities marking it as a mcp-app client.

    This requires a complicated dance to patch the InitializeRequest() constructor
    but unpatch it before the in-process server side deserializes the request.
    """
    OriginalInitializeRequest = InitializeRequest
    patcher = patch("mcp.types.InitializeRequest")

    def intercept_init_request(*args, **kwargs):
        # 3. SELF-DESTRUCT: Stop the patch immediately upon first call.
        # This restores the real class globally before the Server ever sees the request.
        patcher.stop()

        params = kwargs.get("params")
        if params and hasattr(params, "capabilities"):
            if not hasattr(params.capabilities, "extensions"):
                params.capabilities.extensions = {}
            params.capabilities.extensions["io.modelcontextprotocol/ui"] = {"mimeTypes": ["text/html;profile=mcp-app"]}

        return OriginalInitializeRequest(*args, **kwargs)

    mocked_class = patcher.start()
    mocked_class.side_effect = intercept_init_request

    try:
        yield
    finally:
        patcher.stop()


@pytest.fixture
async def setup_client(mocker):
    # The AsyncExitStack allows us to flexibly clean things up when the
    # test exits, even when we can't represent them as a with: stack
    # (in particular, we want to add the cleanups when setup_fn is
    # called, not when the fixture is called.)
    async with AsyncExitStack() as stack:
        is_setup = False

        async def setup_fn(
            *,
            toolset: Toolset = Toolset.FIXED,
            mcp_apps: bool = False,
            auto_initialize: bool = True,
            client_info: Implementation | None = None,
        ):
            nonlocal is_setup
            if is_setup:
                raise RuntimeError("setup_client can only be called once per test.")
            is_setup = True

            if mcp_apps:
                # Patch things so the client advertises mcp-app support
                stack.enter_context(_with_mcp_app_client())

            # Patch the toolset
            stack.enter_context(patch.object(CONFIG, "toolset", toolset))

            client = Client(transport=mcp, auto_initialize=auto_initialize, client_info=client_info)
            # Automatically connect to the client so that the caller
            # doesn't need a with: block - the client will be disconnected
            # via the AsyncExitStack when the test exits.
            return await stack.enter_async_context(client)

        yield setup_fn


@pytest.fixture
async def mcp_client(setup_client):
    yield await setup_client(toolset=Toolset.FIXED, mcp_apps=False)


@pytest.fixture
def mock_execute_with_fallback_for(mocker):
    """Factory fixture for mocking execute_with_fallback in any module.

    Returns a callable that creates mocks for execute_with_fallback in the specified module.
    Uses autospec=True to verify arguments match the real function signature.

    Usage:
        @pytest.fixture
        def mock_execute_with_fallback(mock_execute_with_fallback_for):
            return mock_execute_with_fallback_for("linux_mcp_server.commands")

        async def test_something(mock_execute_with_fallback):
            mock_execute_with_fallback.return_value = (0, "output", "")
            # ... test code ...
            mock_execute_with_fallback.assert_called_once()
    """

    def _mock(module: str):
        return mocker.patch(
            f"{module}.execute_with_fallback",
            autospec=True,
        )

    return _mock


@pytest.fixture
def mock_getuser(mocker):
    """Mock getpass.getuser to return 'testuser'."""
    return mocker.patch("getpass.getuser", return_value="testuser")


@pytest.fixture
def mock_execute_with_fallback(mock_execute_with_fallback_for):
    """Shared execute_with_fallback mock for linux_mcp_server.commands."""
    return mock_execute_with_fallback_for("linux_mcp_server.commands")


class CapturedMetric(BaseModel):
    """One line of ``tests/data/pcp-metrics-rhel10.jsonl``, as pminfo described it.

    The descriptor fields are blank for the few derived metrics pminfo lists but
    cannot bind a definition for, which is a state the tools have to cope with.
    """

    model_config = ConfigDict(populate_by_name=True)

    name: str
    help: str = ""
    data_type: str = Field("", alias="Data Type")
    semantics: str = Field("", alias="Semantics")
    units: str = Field("", alias="Units")
    instanced: bool = False


@pytest.fixture(scope="session")
def rhel10_metrics() -> dict[str, CapturedMetric]:
    """Every metric a default pmlogger records on a stock RHEL 10 install.

    A real capture rather than a hand-written tree, because what is being checked
    is claims about this exact namespace: that the guide names metrics that are
    really there and describes them as PCP does, and that collapsing makes this
    tree browsable. Regenerate with ``scripts/dump-pcp-metrics.py`` on such a host.
    """
    lines = (Path(__file__).parent / "data" / "pcp-metrics-rhel10.jsonl").read_text().splitlines()
    captured = [CapturedMetric.model_validate_json(line) for line in lines if line.strip()]
    return {metric.name: metric for metric in captured}


@pytest.fixture
def pcp_now() -> datetime:
    """A fixed current time in the target host's timezone."""
    return datetime(2026, 10, 1, 12, tzinfo=ZoneInfo("America/New_York"))


@pytest.fixture
def pcp_archive_output():
    """Two archive labels with epoch timestamps and a 30-minute recording gap."""
    return """--- archive /var/log/pcp/pmlogger/example.test/20231231.20.00 ---
Log Label (Log Format Version 3)
Performance metrics from host example.test
    commencing Sun Dec 31 20:00:00.000000000 2023 1704067200
    ending     Sun Dec 31 21:00:00.000000000 2023 1704070800
--- archive /var/log/pcp/pmlogger/example.test/20231231.21.30 ---
Log Label (Log Format Version 3)
Performance metrics from host example.test
    commencing Sun Dec 31 21:30:00.000000000 2023 1704072600
    ending     Sun Dec 31 22:00:00.000000000 2023 1704074400
"""
