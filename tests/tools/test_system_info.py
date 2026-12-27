"""Tests for system information tools."""

import json
import sys

from collections.abc import Callable

import pytest

from fastmcp import exceptions
from fastmcp.client import Client
from pytest_mock import MockType

from linux_mcp_server.utils.pcp import PCP_GUIDE_TOOL


@pytest.fixture
def mock_execute(mock_execute_with_fallback_for):
    return mock_execute_with_fallback_for("linux_mcp_server.commands")


def create_mock_execute_side_effect(command_responses: dict[str, str | Exception]):
    """Create a mock execute side effect function based on command responses.

    command_responses: dict of command_name -> output_string or Exception
    """

    def mock_execute_side_effect(*args, **_kwargs):
        cmd = args[0][0]
        if response := command_responses.get(cmd):
            if isinstance(response, Exception):
                raise response
            return (0, response, "")
        raise AssertionError(f"Unexpected command in test mock: {cmd[0]}")

    return mock_execute_side_effect


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux commands")
@pytest.mark.parametrize(
    "tool, expected",
    (
        (
            "get_system_information",
            (
                ("hostname",),
                ("kernel",),
                ("operating system", "os"),
                ("uptime",),
            ),
        ),
        (
            "get_cpu_information",
            (
                ("cpu", "processor"),
                ("load", "usage"),
            ),
        ),
        (
            "get_memory_information",
            (
                ("memory", "ram"),
                ("total",),
                ("used", "available"),
            ),
        ),
        (
            "get_disk_usage",
            (
                ("source", "target", "size"),
                ("/",),
            ),
        ),
    ),
)
async def test_system_info_tools(tool, expected, mcp_client):
    result = await mcp_client.call_tool(tool, {"host": "localhost"})
    result_text = result.content[0].text.casefold()

    assert all(any(n in result_text for n in case) for case in expected), "Did not find all expected values"


@pytest.mark.parametrize(
    "tool, error_message",
    [
        ("get_memory_information", "Unable to retrieve memory information"),
        ("get_disk_usage", "Unable to retrieve disk usage information"),
    ],
)
async def test_system_info_tools_unsuccessful(tool, error_message, mcp_client, mock_execute):
    mock_execute.return_value = (0, "", "")

    # These tools now raise ToolError when output is unsuccessful
    # The MCP client's raise_on_error=True (default) causes it to raise an exception
    with pytest.raises(exceptions.ToolError, match=error_message):
        await mcp_client.call_tool(tool, {"host": "localhost"})


@pytest.mark.parametrize("tool", ["get_system_information", "get_cpu_information"])
async def test_system_info_tools_empty_output(tool: str, mcp_client: Client, mock_execute: MockType) -> None:
    mock_execute.return_value = (0, "", "")

    result = await mcp_client.call_tool(tool, {"host": "localhost"})

    # These tools now return structured output (JSON), so check for structured content
    # When commands return empty output, the parsers return objects with default/empty values
    assert result.structured_content is not None


@pytest.mark.parametrize(
    "tool, failing_command",
    [
        ("get_system_information", "hostname"),
        ("get_cpu_information", "model"),
    ],
)
async def test_system_info_tools_exception(tool, failing_command, mcp_client, mock_execute):
    command_responses: dict[str, str | Exception] = {failing_command: RuntimeError("Raised intentionally")}
    mock_execute.side_effect = create_mock_execute_side_effect(command_responses)

    with pytest.raises(exceptions.ToolError, match="[Ee]rror"):
        await mcp_client.call_tool(tool, {"host": "localhost"})


async def test_get_memory_information_command_exception(mcp_client, mock_execute):
    """Test get_memory_information when command execution raises an exception."""
    mock_execute.side_effect = RuntimeError("Unexpected error during command execution")

    with pytest.raises(exceptions.ToolError, match="Error gathering memory information"):
        await mcp_client.call_tool("get_memory_information", {"host": "localhost"})


async def test_get_memory_information_parse_error(mcp_client, mock_execute):
    """Test get_memory_information with malformed output that causes parsing to fail."""
    # Return output that will cause int() to fail in parse_free_output
    malformed_output = "Mem: invalid total used free"
    mock_execute.return_value = (0, malformed_output, "")

    with pytest.raises(exceptions.ToolError, match="Error calling tool 'get_memory_information'"):
        await mcp_client.call_tool("get_memory_information", {"host": "localhost"})


async def test_get_disk_usage_parse_error(mcp_client, mock_execute):
    """Test get_disk_usage with unexpected exception during execution."""
    # Mock cmd.run to raise an unexpected exception
    mock_execute.side_effect = ValueError("Raised intentionally")

    with pytest.raises(exceptions.ToolError, match="Error gathering disk usage information"):
        await mcp_client.call_tool("get_disk_usage", {"host": "localhost"})


async def test_get_disk_usage_invalid_json(mcp_client, mock_execute):
    """Test get_disk_usage with invalid JSON output."""
    # Mock cmd.run to return invalid JSON
    mock_execute.return_value = (0, "invalid json {{", "")

    with pytest.raises(exceptions.ToolError, match="Error parsing disk usage information"):
        await mcp_client.call_tool("get_disk_usage", {"host": "localhost"})


async def test_get_disk_usage_null_filesystem_fields(mcp_client, mock_execute):
    """Test get_disk_usage handles null size/used/avail/use% from container mounts.

    On Kubernetes worker nodes, findmnt returns null for projected volumes,
    CSI volumes, and subpath mounts.
    """
    findmnt_json = json.dumps(
        {
            "filesystems": [
                {
                    "source": "/dev/sda1",
                    "fstype": "ext4",
                    "size": "100G",
                    "used": "50G",
                    "avail": "50G",
                    "use%": "50%",
                    "target": "/",
                },
                {
                    "source": "tmpfs",
                    "fstype": "tmpfs",
                    "size": None,
                    "used": None,
                    "avail": None,
                    "use%": None,
                    "target": "/var/lib/kubelet/pods/abc/volumes/kubernetes.io~projected/kube-api-access",
                },
            ]
        }
    )
    mock_execute.return_value = (0, findmnt_json, "")

    result = await mcp_client.call_tool("get_disk_usage", {"host": "localhost"})
    result_text = result.content[0].text
    parsed = json.loads(result_text)

    assert len(parsed["filesystems"]) == 2
    assert parsed["filesystems"][0]["size"] == "100G"
    assert parsed["filesystems"][1]["size"] is None


async def test_get_hardware_information_unexpected_exception(mcp_client, mock_execute):
    """Test get_hardware_information with unexpected exception from command execution."""
    # Mock cmd.run to raise an unexpected exception (not FileNotFoundError)
    mock_execute.side_effect = RuntimeError("Unexpected error")

    with pytest.raises(exceptions.ToolError, match="Error gathering hardware information"):
        await mcp_client.call_tool("get_hardware_information", {"host": "localhost"})


async def test_get_hardware_information_success(mcp_client, mock_execute):
    """Test get_hardware_information with successful command execution."""
    # Mock successful command outputs
    lscpu_output = """Architecture:        x86_64
CPU op-mode(s):      32-bit, 64-bit
Model name:          Intel(R) Core(TM) i7-8565U CPU @ 1.80GHz"""

    lspci_output = """00:00.0 Host bridge: Intel Corporation
00:02.0 VGA compatible controller: Intel Corporation
00:14.0 USB controller: Intel Corporation"""

    lsusb_output = """Bus 001 Device 001: ID 1d6b:0002 Linux Foundation 2.0 root hub
Bus 002 Device 001: ID 1d6b:0003 Linux Foundation 3.0 root hub"""

    command_responses: dict[str, str | Exception] = {
        "lscpu": lscpu_output,
        "lspci": lspci_output,
        "lsusb": lsusb_output,
    }

    mock_execute.side_effect = create_mock_execute_side_effect(command_responses)

    result = await mcp_client.call_tool("get_hardware_information", {"host": "localhost"})

    # Verify structured content exists
    assert result.structured_content is not None
    content = result.structured_content

    # Check that all expected keys are present (lscpu, lspci, lsusb)
    assert "lscpu" in content
    assert "lspci" in content
    assert "lsusb" in content

    # lscpu should be a string
    assert isinstance(content["lscpu"], str)
    assert "Intel(R) Core(TM) i7-8565U" in content["lscpu"]

    # lspci and lsusb should be lists
    assert isinstance(content["lspci"], list)
    assert isinstance(content["lsusb"], list)

    # Check list contents
    assert any("Host bridge" in line for line in content["lspci"])
    assert any("Linux Foundation" in line for line in content["lsusb"])


async def test_get_hardware_information_command_not_found(mcp_client, mock_execute):
    """Test get_hardware_information when a command is not available."""
    lscpu_output = "Architecture:        x86_64"

    command_responses = {
        "lscpu": lscpu_output,
        "lspci": FileNotFoundError("lspci not found"),
        "lsusb": FileNotFoundError("lsusb not found"),
    }

    mock_execute.side_effect = create_mock_execute_side_effect(command_responses)

    result = await mcp_client.call_tool("get_hardware_information", {"host": "localhost"})

    assert result.structured_content is not None
    content = result.structured_content

    # lscpu should have output
    assert "Architecture" in content["lscpu"]

    # lspci and lsusb should have "command not available" messages
    assert "lspci command not available" in content["lspci"]
    assert "lsusb command not available" in content["lsusb"]


async def test_get_hardware_information_command_failure(mcp_client, mock_execute):
    """Test get_hardware_information when a command fails."""
    mock_execute.return_value = (1, "", "Permission denied")

    result = await mcp_client.call_tool("get_hardware_information", {"host": "localhost"})

    assert result.structured_content is not None
    content = result.structured_content

    # Check that error messages are included for failed commands
    for cmd_name in ["lscpu", "lspci", "lsusb"]:
        assert cmd_name in content
        assert "Error retrieving" in content[cmd_name]


async def test_get_hardware_information_remote_execution(mcp_client, mock_execute):
    """Test get_hardware_information with remote host parameter."""
    mock_execute.return_value = (0, "Remote hardware output", "")

    result = await mcp_client.call_tool("get_hardware_information", {"host": "remote.host.com"})

    assert result.structured_content is not None

    # Verify execute was called with host parameter
    mock_execute.assert_called()
    call_kwargs = mock_execute.call_args[1]
    assert call_kwargs["host"] == "remote.host.com"


class TestPcpStatus:
    """get_system_information reports PCP availability alongside the basics."""

    @staticmethod
    def responder(
        overrides: dict[str, tuple[int, str, str] | Exception] | None = None,
    ) -> Callable[..., tuple[int, str, str]]:
        """Answer each command by name, so tests only state what they care about."""
        defaults: dict[str, tuple[int, str, str] | Exception] = {
            "hostname": (0, "example.test\n", ""),
            "cat": (0, 'NAME="Fedora Linux"\nVERSION_ID="42"\n', ""),
            "uname": (0, "6.14.0\n", ""),
            "uptime": (0, "up 2 hours\n", ""),
            # Installation checks rely on the exit code, not nonempty stdout.
            "pmrep": (0, "", ""),
            "pmlogger": (0, "", ""),
            "systemctl": (0, "active\n", ""),
            "timedatectl": (0, "America/New_York\n", ""),
            "pminfo": (
                0,
                "\npmcd.pmlogger.archive\n"
                '    inst [0 or "primary"] value "/var/log/pcp/pmlogger/example.test.localdomain/20260904.00.10"\n',
                "",
            ),
            "pmdumplog": (0, "", ""),
        }
        defaults.update(overrides or {})

        def respond(args: tuple[str, ...], **_kwargs: object) -> tuple[int, str, str]:
            name = args[-1] if args[0] == "sh" else args[0]
            response = defaults[name]
            if isinstance(response, Exception):
                raise response
            return response

        return respond

    async def call(self, mcp_client, mock_execute, overrides=None):
        mock_execute.side_effect = self.responder(overrides)
        result = await mcp_client.call_tool("get_system_information", {"host": "localhost"})
        return result.structured_content["pcp"]

    async def test_reports_a_healthy_installation(
        self, mcp_client: Client, mock_execute: MockType, pcp_archive_output: str
    ) -> None:
        pcp = await self.call(mcp_client, mock_execute, {"pmdumplog": (0, pcp_archive_output, "")})

        assert pcp["installed"] is True
        assert pcp["missing_commands"] == []
        assert pcp["pmcd_running"] is True
        assert pcp["pmlogger_running"] is True
        install_checks = [call.args[0] for call in mock_execute.call_args_list if call.args[0][0] == "sh"]
        assert install_checks == [
            ("sh", "-c", 'command -v "$1"', "sh", "pmrep"),
            ("sh", "-c", 'command -v "$1"', "sh", "pmlogger"),
        ]

        assert pcp["available_time_ranges"] == [
            {"start": "2023-12-31T19:00:00-05:00", "end": "2023-12-31T21:00:00-05:00"}
        ]

    async def test_points_at_the_metrics_guide(self, mcp_client, mock_execute, pcp_archive_output):
        """The guide pointer rides along with the news that PCP is usable."""
        pcp = await self.call(mcp_client, mock_execute, {"pmdumplog": (0, pcp_archive_output, "")})

        assert PCP_GUIDE_TOOL in pcp["metrics_guide"]

    async def test_reports_pcp_absent_when_required_commands_are_missing(
        self, mcp_client: Client, mock_execute: MockType
    ) -> None:
        """pmrep ships separately from pmlogger, so name what is missing rather than just saying "not installed"."""
        pcp = await self.call(mcp_client, mock_execute, {"pmrep": (1, "", "")})

        assert pcp["installed"] is False
        assert pcp["missing_commands"] == ["pmrep"]
        assert pcp["available_time_ranges"] is None
        # Nothing to read the guide for, so don't spend context pointing at it.
        assert pcp["metrics_guide"] is None
        commands_run = {call.args[0][0] for call in mock_execute.call_args_list}
        assert commands_run.isdisjoint({"systemctl", "timedatectl", "pminfo", "pmdumplog"})

    async def test_check_exceptions_are_reported(self, mcp_client: Client, mock_execute: MockType) -> None:
        with pytest.raises(exceptions.ToolError, match="ssh: connect failed"):
            await self.call(mcp_client, mock_execute, {"systemctl": OSError("ssh: connect failed")})

    async def test_inactive_services_are_not_errors(self, mcp_client: Client, mock_execute: MockType) -> None:
        """Archives are discovered through pmcd, so a stopped pmcd reports no ranges rather than failing."""
        pcp = await self.call(
            mcp_client,
            mock_execute,
            {"systemctl": (3, "inactive\n", ""), "pminfo": (1, "", "Cannot connect to PMCD")},
        )

        assert pcp["installed"] is True
        assert pcp["pmcd_running"] is False
        assert pcp["pmlogger_running"] is False
        assert pcp["available_time_ranges"] is None
        commands_run = {call.args[0][0] for call in mock_execute.call_args_list}
        assert commands_run.isdisjoint({"timedatectl", "pminfo", "pmdumplog"})

    async def test_pmcd_without_pmlogger_is_not_an_error(self, mcp_client: Client, mock_execute: MockType) -> None:
        """pmcd can run without pmlogger; it then names no primary archive, so there are no ranges to report."""
        respond = self.responder({"pminfo": (0, "\npmcd.pmlogger.archive\nNo value(s) available!\n", "")})

        def only_pmcd_active(args: tuple[str, ...], **kwargs: object) -> tuple[int, str, str]:
            if args[:2] == ("systemctl", "is-active") and args[-1] != "pmcd":
                return (3, "inactive\n", "")
            return respond(args, **kwargs)

        mock_execute.side_effect = only_pmcd_active
        result = await mcp_client.call_tool("get_system_information", {"host": "localhost"})
        info = result.structured_content
        assert info is not None
        pcp = info["pcp"]

        assert info["hostname"] == "example.test"
        assert pcp["installed"] is True
        assert pcp["pmcd_running"] is True
        assert pcp["pmlogger_running"] is False
        assert pcp["available_time_ranges"] is None
        commands_run = {call.args[0][0] for call in mock_execute.call_args_list}
        assert commands_run.isdisjoint({"pminfo", "pmdumplog"})

    async def test_empty_archives_leave_the_ranges_out(self, mcp_client: Client, mock_execute: MockType) -> None:
        """pmlogger may be running without having written an archive worth reporting yet."""
        pcp = await self.call(mcp_client, mock_execute, {"pmdumplog": (0, "", "")})

        assert pcp["installed"] is True
        assert pcp["available_time_ranges"] is None

    async def test_unknown_timezone_is_reported(self, mcp_client: Client, mock_execute: MockType) -> None:
        with pytest.raises(exceptions.ToolError, match="command exited with status 1: not found"):
            await self.call(mcp_client, mock_execute, {"timedatectl": (1, "", "not found")})
        assert mock_execute.call_args.args[0][0] == "timedatectl"

    async def test_archives_are_read_where_pmcd_says_they_are(self, mcp_client, mock_execute, pcp_archive_output):
        """The ranges reported here must come from the archives the query tools read."""
        await self.call(mcp_client, mock_execute, {"pmdumplog": (0, pcp_archive_output, "")})

        dumped = next(call.args[0] for call in mock_execute.call_args_list if call.args[0][0] == "pmdumplog")
        assert dumped[-1] == "/var/log/pcp/pmlogger/example.test.localdomain"

    async def test_an_undiscoverable_archive_is_reported(self, mcp_client: Client, mock_execute: MockType) -> None:
        """Guessing the directory from the hostname would read the wrong host's archives."""
        with pytest.raises(exceptions.ToolError, match="Cannot connect to PMCD"):
            await self.call(mcp_client, mock_execute, {"pminfo": (1, "", "Cannot connect to PMCD")})
        assert not any(call.args[0][0] == "pmdumplog" for call in mock_execute.call_args_list)
