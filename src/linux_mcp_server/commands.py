"""Command registry for unified local and remote execution.

This module provides a centralized registry of commands used by tools,
enabling consistent execution across local and remote systems.
"""

from collections.abc import Mapping
from collections.abc import Sequence
from types import MappingProxyType

from pydantic import BaseModel
from pydantic import ConfigDict

from linux_mcp_server.connection.ssh import execute_with_fallback
from linux_mcp_server.utils.types import Host


class CommandSpec(BaseModel):
    """Specification for a single command with optional fallback.

    Attributes:
        args: Command arguments as a tuple of strings.
        fallback: Alternative command arguments if primary fails.
        optional_flags: Maps parameter names to flag arguments that are added
            when the parameter is truthy. For example:
            {"unit": ["--unit", "{unit}"]} adds "--unit <value>" when unit is provided.
    """

    model_config = ConfigDict(frozen=True)

    args: tuple[str, ...]
    fallback: tuple[str, ...] | None = None
    optional_flags: Mapping[str, tuple[str, ...]] | None = None

    async def run(self, host: Host, **kwargs: object) -> tuple[int, str, str]:
        """Run the command with optional fallback.

        Args:
            host: Host to run the command on; LOCALHOST runs it locally.
            **kwargs: Additional arguments passed to substitute_command_args.
        """
        args = list(substitute_command_args(self.args, **kwargs))
        if self.optional_flags:
            for param_name, flag_args in self.optional_flags.items():
                if kwargs.get(param_name):
                    args.extend(substitute_command_args(flag_args, **kwargs))

        returncode, stdout, stderr = await execute_with_fallback(tuple(args), fallback=self.fallback, host=host)
        stdout = stdout if isinstance(stdout, str) else stdout.decode("utf-8", errors="replace")
        stderr = stderr if isinstance(stderr, str) else stderr.decode("utf-8", errors="replace")
        return returncode, stdout, stderr

    async def run_bytes(self, host: Host, **kwargs: object) -> tuple[int, bytes, bytes]:
        """Run the command with optional fallback and return raw bytes.

        Args:
            host: Host to run the command on; LOCALHOST runs it locally.
            **kwargs: Additional arguments passed to substitute_command_args.
        """
        args = list(substitute_command_args(self.args, **kwargs))
        if self.optional_flags:
            for param_name, flag_args in self.optional_flags.items():
                if kwargs.get(param_name):
                    args.extend(substitute_command_args(flag_args, **kwargs))

        returncode, stdout, stderr = await execute_with_fallback(
            tuple(args), fallback=self.fallback, host=host, encoding=None
        )
        stdout = stdout if isinstance(stdout, bytes) else stdout.encode("utf-8")
        stderr = stderr if isinstance(stderr, bytes) else stderr.encode("utf-8")
        return returncode, stdout, stderr


class CommandGroup(BaseModel):
    """Group of related commands for multi-command tool operations.

    Attributes:
        commands: Named commands within the group.
    """

    model_config = ConfigDict(frozen=True)

    commands: Mapping[str, CommandSpec]


# All commands are wrapped in CommandGroup for consistency and future expandability.
# Single-command tools use the "default" subcommand pattern, while multi-command
# tools (e.g., system_info, cpu_info, hardware_info) use named subcommands.
# This unified structure eliminates type-checking boilerplate in consuming code.
COMMANDS: Mapping[str, CommandGroup] = MappingProxyType(
    {
        # === Services ===
        "list_services": CommandGroup(
            commands={
                "default": CommandSpec(args=("systemctl", "list-units", "--type=service", "--all", "--no-pager")),
            }
        ),
        "running_services": CommandGroup(
            commands={
                "default": CommandSpec(
                    args=("systemctl", "list-units", "--type=service", "--state=running", "--no-pager")
                ),
            }
        ),
        "service_status": CommandGroup(
            commands={
                "default": CommandSpec(args=("systemctl", "status", "--no-pager", "--full", "--", "{service_name}")),
            }
        ),
        "service_logs": CommandGroup(
            commands={
                "default": CommandSpec(args=("journalctl", "-u", "{service_name}", "-n", "{lines}", "--no-pager")),
            }
        ),
        # === Network ===
        "network_connections": CommandGroup(
            commands={
                "default": CommandSpec(
                    args=("ss", "-tunap"),
                    fallback=("netstat", "-tunap"),
                ),
            }
        ),
        "listening_ports": CommandGroup(
            commands={
                "default": CommandSpec(
                    args=("ss", "-tulnp"),
                    fallback=("netstat", "-tulnp"),
                ),
            }
        ),
        "network_interfaces": CommandGroup(
            commands={
                "brief": CommandSpec(args=("ip", "-brief", "address")),
                "detail": CommandSpec(args=("ip", "address")),
                "stats": CommandSpec(args=("cat", "/proc/net/dev")),
            }
        ),
        # === Logs ===
        "journal_logs": CommandGroup(
            commands={
                "default": CommandSpec(
                    args=("journalctl", "--no-pager"),
                    optional_flags={
                        "unit": ("--unit", "{unit}"),
                        "priority": ("--priority", "{priority}"),
                        "since": ("--since", "{since}"),
                        "transport": ("_TRANSPORT={transport}",),
                        "first_lines": ("-n", "+{first_lines}"),
                        "last_lines": ("-n", "{last_lines}"),
                    },
                ),
            }
        ),
        "read_log_file": CommandGroup(
            commands={
                "head": CommandSpec(args=("head", "-n", "{lines}", "{log_path}")),
                "tail": CommandSpec(args=("tail", "-n", "{lines}", "{log_path}")),
            }
        ),
        # === Processes ===
        "list_processes": CommandGroup(
            commands={
                "default": CommandSpec(args=("ps", "aux", "--sort=-%cpu")),
            }
        ),
        "process_info": CommandGroup(
            commands={
                "ps_detail": CommandSpec(
                    args=("ps", "-p", "{pid}", "-o", "pid,user,stat,pcpu,pmem,vsz,rss,etime,comm,args")
                ),
                "proc_status": CommandSpec(args=("cat", "/proc/{pid}/status")),
            }
        ),
        # === Storage ===
        "list_block_devices": CommandGroup(
            commands={
                "default": CommandSpec(
                    args=(
                        "lsblk",
                        "-o",
                        "NAME,SIZE,TYPE,MOUNTPOINT,FSTYPE,MODEL",
                        "--json",
                    )
                ),
            }
        ),
        "disk_usage": CommandGroup(
            commands={
                "default": CommandSpec(
                    args=("findmnt", "--df", "--json"),
                ),
            }
        ),
        # -L so a start path that is a symlink is entered and symlinked entries resolve to their targets;
        # -xtype l catches every symlink on GNU find, including broken ones, which -type cannot name under -L.
        # du lists only directories (symlinked ones included) even with -L; see the tool docstrings.
        "list_directories_size": CommandGroup(
            commands={
                "default": CommandSpec(args=("du", "-L", "-b", "--one-file-system", "--max-depth=1", "{path}")),
            }
        ),
        "list_directories_name": CommandGroup(
            commands={
                "default": CommandSpec(
                    args=(
                        "find",
                        "-L",
                        "{path}",
                        "-mindepth",
                        "1",
                        "-maxdepth",
                        "1",
                        "(",
                        "-type",
                        "d",
                        "-o",
                        "-xtype",
                        "l",
                        ")",
                        "-printf",
                        "%f\\n",
                    )
                ),
            }
        ),
        # Include the target's offset so we can show its local time without a separate timezone lookup.
        "list_directories_modified": CommandGroup(
            commands={
                "default": CommandSpec(
                    args=(
                        "find",
                        "-L",
                        "{path}",
                        "-mindepth",
                        "1",
                        "-maxdepth",
                        "1",
                        "(",
                        "-type",
                        "d",
                        "-o",
                        "-xtype",
                        "l",
                        ")",
                        "-printf",
                        "%T@:%Tz\\t%f\\n",
                    )
                ),
            }
        ),
        "list_files_size": CommandGroup(
            commands={
                "default": CommandSpec(
                    args=(
                        "find",
                        "-L",
                        "{path}",
                        "-mindepth",
                        "1",
                        "-maxdepth",
                        "1",
                        "(",
                        "-type",
                        "f",
                        "-o",
                        "-xtype",
                        "l",
                        ")",
                        "-printf",
                        "%s\\t%f\\n",
                    )
                ),
            }
        ),
        "list_files_name": CommandGroup(
            commands={
                "default": CommandSpec(
                    args=(
                        "find",
                        "-L",
                        "{path}",
                        "-mindepth",
                        "1",
                        "-maxdepth",
                        "1",
                        "(",
                        "-type",
                        "f",
                        "-o",
                        "-xtype",
                        "l",
                        ")",
                        "-printf",
                        "%f\\n",
                    )
                ),
            }
        ),
        # Include the target's offset so we can show its local time without a separate timezone lookup.
        "list_files_modified": CommandGroup(
            commands={
                "default": CommandSpec(
                    args=(
                        "find",
                        "-L",
                        "{path}",
                        "-mindepth",
                        "1",
                        "-maxdepth",
                        "1",
                        "(",
                        "-type",
                        "f",
                        "-o",
                        "-xtype",
                        "l",
                        ")",
                        "-printf",
                        "%T@:%Tz\\t%f\\n",
                    )
                ),
            }
        ),
        # Name and target type of every symlink one level under the path; the listing tools keep the
        # links of the right type by it. Without -L here, -type l matches every symlink in one pass,
        # and %Y reports the target's type (findutils 4.9 prints N for a broken link).
        "list_symlinks": CommandGroup(
            commands={
                "default": CommandSpec(
                    args=(
                        "find",
                        "-H",
                        "{path}",
                        "-mindepth",
                        "1",
                        "-maxdepth",
                        "1",
                        "-type",
                        "l",
                        "-printf",
                        "%Y\\t%f\\n",
                    )
                ),
            }
        ),
        "read_file": CommandGroup(
            commands={
                "default": CommandSpec(args=("head", "--bytes", "{max_bytes}", "--", "{path}")),
            }
        ),
        "read_file_size": CommandGroup(
            commands={
                "default": CommandSpec(args=("stat", "--dereference", "--format", "%s", "--", "{path}")),
            }
        ),
        # === System Info ===
        "system_info": CommandGroup(
            commands={
                "hostname": CommandSpec(args=("hostname",)),
                "os_release": CommandSpec(args=("cat", "/etc/os-release")),
                "kernel": CommandSpec(args=("uname", "-r")),
                "arch": CommandSpec(args=("uname", "-m")),
                "uptime": CommandSpec(args=("uptime", "-p")),
                "boot_time": CommandSpec(args=("uptime", "-s")),
            }
        ),
        "host_info": CommandGroup(
            commands={
                "timezone": CommandSpec(
                    args=("timedatectl", "show", "-p", "Timezone", "--value"),
                    fallback=("cat", "/etc/timezone"),
                ),
            }
        ),
        "cpu_info": CommandGroup(
            commands={
                "model": CommandSpec(args=("grep", "-m", "1", "model name", "/proc/cpuinfo")),
                "logical_cores": CommandSpec(args=("grep", "-c", "^processor", "/proc/cpuinfo")),
                "physical_cores": CommandSpec(args=("grep", "^core id", "/proc/cpuinfo")),
                "frequency": CommandSpec(args=("grep", "-m", "1", "cpu MHz", "/proc/cpuinfo")),
                "load_avg": CommandSpec(args=("cat", "/proc/loadavg")),
                "top_snapshot": CommandSpec(args=("top", "-bn1")),
            }
        ),
        "memory_info": CommandGroup(
            commands={
                "free": CommandSpec(args=("free", "-b", "-w")),
            }
        ),
        "hardware_info": CommandGroup(
            commands={
                "lscpu": CommandSpec(args=("lscpu",)),
                "lspci": CommandSpec(args=("lspci",)),
                "lsusb": CommandSpec(args=("lsusb",)),
            }
        ),
        # === PCP ===
        "pcp_status": CommandGroup(
            commands={
                "installed": CommandSpec(args=("sh", "-c", 'command -v "$1"', "sh", "{command}")),
                "pmcd_running": CommandSpec(args=("systemctl", "is-active", "pmcd")),
                "pmlogger_running": CommandSpec(args=("systemctl", "is-active", "pmlogger")),
                "archive_ranges": CommandSpec(args=("pmdumplog", "-l", "-x", "-x", "-x", "-z", "{archive}")),
            }
        ),
        "pcp_metrics_list": CommandGroup(
            commands={
                # Pass the archive so that we list the metrics that were logged and
                # can be queried. pminfo takes the namespace to walk as a positional
                # argument, and walks the whole namespace when given none.
                "default": CommandSpec(
                    args=("pminfo", "-t", "--archive", "{archive}"),
                    optional_flags={"prefix": ("{prefix}",)},
                ),
            }
        ),
        "pcp_primary_archive": CommandGroup(
            commands={
                "default": CommandSpec(args=("pminfo", "-f", "pmcd.pmlogger.archive")),
            }
        ),
        "pcp_query_metrics": CommandGroup(
            commands={
                "default": CommandSpec(
                    args=(
                        "pmrep",
                        "--archive",
                        "{archive}",
                        "--start",
                        "{start_time}",
                        "--output",
                        "csv",
                        "--timezone",
                        "UTC",
                        "--timestamp-format",
                        "%Y-%m-%dT%H:%M:%SZ",
                    ),
                    optional_flags={
                        "end_time": ("--finish", "{end_time}"),
                        "interval": ("--interval", "{interval}"),
                        "samples": ("--samples", "{samples}"),
                    },
                ),
            }
        ),
        "pcp_xsos_live": CommandGroup(
            commands={
                "default": CommandSpec(args=("pcp", "xsos", "--all", "--nocolor")),
            }
        ),
        "pcp_xsos_archive": CommandGroup(
            commands={
                "default": CommandSpec(
                    args=("pcp", "xsos", "--all", "--nocolor", "--archive", "{archive}", "--origin", "{origin}"),
                ),
            }
        ),
    }
)


def get_command_group(name: str) -> CommandGroup:
    """Get a command group from the registry.

    Use this when you need to iterate over all subcommands in a group.

    Args:
        name: The command group name in the registry.

    Returns:
        The CommandGroup for the given name.

    Raises:
        KeyError: If the command name is not found in the registry.
    """
    try:
        return COMMANDS[name]
    except KeyError as e:
        available = ", ".join(sorted(COMMANDS.keys()))
        raise KeyError(f"Command '{name}' not found in registry. Available: {available}") from e


def get_command(name: str, subcommand: str = "default") -> CommandSpec:
    """Get a command spec from the registry.

    Args:
        name: The command name in the registry.
        subcommand: The subcommand key within the group (default: "default").

    Returns:
        The CommandSpec for the given name and subcommand.

    Raises:
        KeyError: If the command name or subcommand is not found.
    """
    group = get_command_group(name)
    try:
        return group.commands[subcommand]
    except KeyError as e:
        available = ", ".join(sorted(group.commands.keys()))
        raise KeyError(f"Subcommand '{subcommand}' not found for '{name}'. Available: {available}") from e


def substitute_command_args(args: Sequence[str], **kwargs: object) -> tuple[str, ...]:
    """Substitute placeholder values in command arguments.

    Args:
        args: Sequence of command arguments, possibly with {placeholder} values.
        **kwargs: Key-value pairs to substitute into placeholders.

    Returns:
        Tuple of command arguments with placeholders replaced.

    Raises:
        ValueError: If any placeholders are missing from kwargs or remain
            unsubstituted after replacement.

    Example:
        >>> substitute_command_args(("ps", "-p", "{pid}"), pid=1234)
        ("ps", "-p", "1234")
    """
    try:
        result = tuple(arg.format(**kwargs) for arg in args)
    except KeyError as e:
        raise ValueError(f"Missing required placeholder: {e}") from e

    # Validate all placeholders were replaced (catches edge cases like nested braces)
    for arg in result:
        if "{" in arg and "}" in arg:
            raise ValueError(f"Unsubstituted placeholder in command argument: {arg}")

    return result
