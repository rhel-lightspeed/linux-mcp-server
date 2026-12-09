"""SSH executor for remote command execution.

This module provides functionality to execute commands on remote systems via SSH,
with connection pooling and SSH key discovery. It seamlessly routes commands to
either local or remote execution based on the provided parameters.
"""

import asyncio
import logging
import os
import shlex
import shutil
import subprocess

from collections.abc import AsyncIterator
from collections.abc import Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

import asyncssh

from linux_mcp_server.audit import CommandDescription
from linux_mcp_server.audit import log_command_execution
from linux_mcp_server.audit import log_ssh_connect
from linux_mcp_server.audit import Status
from linux_mcp_server.config import CONFIG
from linux_mcp_server.execution_context import get_execution_context
from linux_mcp_server.utils.types import Host
from linux_mcp_server.utils.types import LOCALHOST


logger = logging.getLogger(__name__)


def discover_ssh_key() -> str | None:
    """
    Discover SSH private key for authentication.

    Checks in order:
    1. LINUX_MCP_SSH_KEY_PATH environment variable
    2. Default locations: ~/.ssh/id_ed25519, ~/.ssh/id_rsa, ~/.ssh/id_ecdsa

    Returns:
        Path to SSH private key if found, None otherwise.
    """
    logger.debug("Discovering SSH key for authentication")

    env_key = CONFIG.ssh_key_path
    if env_key:
        logger.debug(f"Checking SSH key from environment: {env_key}")
        key_path = Path(env_key)
        if key_path.exists() and key_path.is_file():
            logger.debug(f"Using SSH key from environment: {env_key}")
            return str(key_path)
        else:
            logger.warning(f"SSH key specified in LINUX_MCP_SSH_KEY_PATH not found: {env_key}")
            return None

    # Check default locations (prefer modern algorithms)
    if CONFIG.search_for_ssh_key:
        home = Path.home()
        default_keys = [
            home / ".ssh" / "id_ed25519",
            home / ".ssh" / "id_ecdsa",
            home / ".ssh" / "id_rsa",
        ]

        logger.debug(f"Checking default SSH key locations: {[str(k) for k in default_keys]}")

        for key_path in default_keys:
            if key_path.exists() and key_path.is_file():
                logger.debug(f"Using SSH key: {key_path}")
                return str(key_path)

        logger.warning("No SSH private key found in default locations")

    logger.debug("Not providing an SSH key")


class _PooledConnection:
    """A pooled SSH connection, possibly still being opened, and how it is being used."""

    def __init__(self, key: str, connecting: "asyncio.Task[asyncssh.SSHClientConnection]"):
        self.key = key
        self.connecting = connecting
        self.active = 0  # Number of callers currently using the connection
        self.idle_timer: asyncio.TimerHandle | None = None

    @property
    def conn(self) -> asyncssh.SSHClientConnection:
        """The connection, once it has been opened."""
        return self.connecting.result()

    def is_closed(self) -> bool:
        """Whether the connection has closed or failed to open; False while it is still being opened."""
        if not self.connecting.done():
            return False
        return self.connecting.exception() is not None or self.conn.is_closed()

    def close(self) -> None:
        """Close the connection, or stop opening it."""
        if not self.is_closed():
            if not self.connecting.done():
                self.connecting.cancel()
            else:
                self.conn.close()

    def cancel_idle_timer(self) -> None:
        if self.idle_timer is not None:
            self.idle_timer.cancel()
            self.idle_timer = None


class SSHConnectionManager:
    """
    Manages SSH connections with connection pooling.

    This class implements a singleton pattern to maintain a pool of SSH connections
    across the lifetime of the application, improving performance by reusing
    connections to the same hosts. A connection that no command has used for
    CONFIG.ssh_idle_timeout seconds is closed and dropped from the pool.
    """

    _instance: Optional["SSHConnectionManager"] = None
    _connections: dict[str, _PooledConnection]
    _ssh_key: str | None

    def __new__(cls):
        """Implement singleton pattern."""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._connections = {}
            cls._instance._ssh_key = discover_ssh_key()
        return cls._instance

    @asynccontextmanager
    async def _use_connection(self, host: Host) -> AsyncIterator[asyncssh.SSHClientConnection]:
        """Use a pooled connection to a host for the duration of the context."""
        pooled = await self._take_pooled(host)
        try:
            yield pooled.conn
        finally:
            self._release_pooled(pooled)

    async def _take_pooled(self, host: Host) -> _PooledConnection:
        """
        Get the pooled connection to a host, connecting if needed, and mark it in use.

        A connection in use is never closed for being idle. The caller must hand it back
        with _release_pooled() when done.

        Raises:
            ConnectionError: If connection fails
        """
        # Get SSH credentials from ExecutionContext if available
        context = get_execution_context()
        if context is not None:
            ssh_key = str(context.ssh_key_path) if context.ssh_key_path else self._ssh_key
            username = context.ssh_key_user or CONFIG.user
        else:
            # No context set - use defaults
            ssh_key = self._ssh_key
            username = CONFIG.user

        # Build pool key including SSH key and username to avoid connection reuse conflicts
        key = f"{host}:{ssh_key or 'default'}:{username or 'default'}"

        pooled = self._connections.get(key)
        if pooled is not None and pooled.is_closed():
            logger.debug(f"SSH_POOL: remove_closed_connection | connection={key}")
            pooled.cancel_idle_timer()
            del self._connections[key]
            pooled = None

        # The connection is pooled while it is still being opened, so that concurrent callers
        # share it rather than each opening their own.
        reused = pooled is not None
        if pooled is None:
            pooled = _PooledConnection(key, asyncio.create_task(self._connect(host, key, ssh_key, username)))
            self._connections[key] = pooled
            logger.debug(f"SSH_POOL: add_connection | connections={len(self._connections)}")
        else:
            logger.debug(f"SSH_REUSE: {key} | pool_size={len(self._connections)}")

        pooled.cancel_idle_timer()
        pooled.active += 1
        try:
            # Shielded, so that a caller giving up does not stop the connection opening for others
            conn = await asyncio.shield(pooled.connecting)
        except BaseException:
            self._release_pooled(pooled)
            raise

        if reused:
            log_ssh_connect(
                host,
                username=conn.get_extra_info("username"),
                status=Status.success,
                reused=True,
                key_path=ssh_key,
            )
        return pooled

    def _release_pooled(self, pooled: _PooledConnection) -> None:
        """Hand back a connection from _take_pooled(); once no one is using it, it may be closed as idle."""
        pooled.active -= 1
        # A connection that was replaced in the pool while in use is no longer ours to manage.
        if pooled.active == 0 and self._connections.get(pooled.key) is pooled:
            pooled.idle_timer = asyncio.get_running_loop().call_later(CONFIG.ssh_idle_timeout, self._close_idle, pooled)

    def _close_idle(self, pooled: _PooledConnection) -> None:
        """Close a pooled connection that no one has used for CONFIG.ssh_idle_timeout seconds."""
        logger.debug(f"SSH_POOL: close_idle_connection | connection={pooled.key}")
        pooled.idle_timer = None
        del self._connections[pooled.key]
        pooled.close()

    async def _connect(
        self, host: Host, key: str, ssh_key: str | None, username: str | None
    ) -> asyncssh.SSHClientConnection:
        """Open a new SSH connection to a host."""
        # DEBUG level: Log connection attempt before it completes
        logger.debug(f"SSH_CONNECTING: {key} | key={ssh_key or 'none'}")

        try:
            # Determine host key verification settings
            if CONFIG.verify_host_keys:
                known_hosts = str(CONFIG.effective_known_hosts_path)
            else:
                logger.warning("SSH host key verification disabled - vulnerable to MITM attacks")
                known_hosts = None

            connect_kwargs = {
                "host": host,
                "known_hosts": known_hosts,
                "passphrase": CONFIG.key_passphrase.get_secret_value() or None,
                # Detect a peer that has silently gone away (no FIN or RST) instead of
                # waiting minutes for TCP to give up; a pending channel open or command
                # fails with ConnectionLost once keepalives go unanswered.
                "keepalive_interval": CONFIG.ssh_keepalive_interval,
            }

            # Use custom SSH key if provided, otherwise use default
            if ssh_key:
                connect_kwargs["client_keys"] = [ssh_key]

            # Use custom username if provided, otherwise use CONFIG.user
            if username:
                connect_kwargs["username"] = username

            conn = await asyncssh.connect(**connect_kwargs)

        except asyncssh.PermissionDenied as e:
            # Use audit log for authentication failure
            error_msg = str(e)
            log_ssh_connect(host, status=Status.failed, error=f"Permission denied: {error_msg}")
            raise ConnectionError(f"Authentication failed for {host}") from e
        except asyncssh.Error as e:
            # Use audit log for connection failure
            error_msg = str(e)
            log_ssh_connect(host, status=Status.failed, error=error_msg)
            raise ConnectionError(f"Failed to connect to {host}: {e}") from e

        # Log successful connection using audit function
        log_ssh_connect(
            host,
            username=conn.get_extra_info("username"),
            status=Status.success,
            reused=False,
            key_path=ssh_key,
        )
        return conn

    async def execute_remote(
        self,
        command: Sequence[str],
        host: Host,
        timeout: int = CONFIG.command_timeout,
        encoding: str | None = "utf-8",
        *,
        description: CommandDescription | None = None,
    ) -> tuple[int, str | bytes, str | bytes]:
        """
        Execute a command on a remote host via SSH.

        Commands are subject to a timeout to prevent indefinite hangs. The timeout
        can be specified per-call or defaults to CONFIG.command_timeout (30s).

        Args:
            command: Command and arguments to execute
            host: Remote host address
            username: SSH username
            timeout: Command timeout in seconds. Defaults to CONFIG.command_timeout.
                Use for commands that need longer execution time.
            encoding: Character encoding for stdout/stderr. Defaults to "utf-8".
                Set to None to receive raw bytes for commands that may output
                binary content.
            description: Optional description for the command audit record when executing a wrapper.

        Returns:
            Tuple of (return_code, stdout, stderr) where stdout and stderr are strings
            if encoding is not None, otherwise bytes.

        Raises:
            ConnectionError: If SSH connection fails or command times out
        """
        with log_command_execution(shlex.join(command), host, description=description) as execution:
            async with self._use_connection(host) as conn:
                bin = command[0]
                if not Path(bin).is_absolute():
                    bin = await get_remote_bin_path(bin, host, conn)

                cmd_str = shlex.join([bin, *command[1:]])
                logger.debug("Executing remote command", extra={"command": cmd_str, "host": host})

                try:
                    result = await conn.run(cmd_str, check=False, timeout=timeout, encoding=encoding)
                except asyncssh.TimeoutError:
                    raise ConnectionError(
                        f"Command timed out after {timeout}s on {conn.get_extra_info('username')}@{host}"
                    ) from None
                except asyncssh.Error as exc:
                    raise ConnectionError(f"Failed to execute command on {host}: {exc}") from exc

                # asyncssh returns rather than raising when the connection drops while the command
                # runs (e.g. keepalives went unanswered); the command then reported no exit status.
                if result.exit_status is None:
                    raise ConnectionError(
                        f"Connection to {conn.get_extra_info('username')}@{host} was lost before the command "
                        "finished; it may or may not have completed"
                    )

                return_code = result.exit_status
                execution.set_exit_status(return_code)

                stdout = result.stdout if result.stdout else b"" if encoding is None else ""
                stderr = result.stderr if result.stderr else b"" if encoding is None else ""

                return return_code, stdout, stderr

    async def close_all(self):
        """Close all SSH connections."""
        connection_count = len(self._connections)
        logger.debug(f"Closing {connection_count} SSH connections")

        for key, pooled in list(self._connections.items()):
            pooled.cancel_idle_timer()
            try:
                logger.debug(f"SSH_CLOSE: {key}")
                conn = await pooled.connecting
                conn.close()
                await conn.wait_closed()
            except Exception as e:
                logger.warning(f"Error closing connection to {key}: {e}")

        self._connections.clear()
        logger.debug(f"SSH_POOL: cleared | closed_connections={connection_count}")


# Global connection manager instance
_connection_manager = SSHConnectionManager()


def get_bin_path(command: str) -> str:
    """Get the full path to an executable.

    Raises FileNotFoundError if not found.
    """
    sbin_paths = ("/sbin", "/usr/sbin", "/usr/local/sbin")
    path = os.getenv("PATH", "").split(os.pathsep)
    path.extend(new_path for new_path in sbin_paths if new_path not in path)
    path = os.pathsep.join(path)
    bin_path = shutil.which(command, path=path)
    if bin_path is None:
        raise FileNotFoundError(f"Unable to find '{command}'")

    return bin_path


async def get_remote_bin_path(
    command: str,
    hostname: Host,
    connection: asyncssh.SSHClientConnection,
    timeout: int = CONFIG.command_timeout,
) -> str:
    """Get the full path to an executable on a remote system.

    Raises FileNotFoundError if not found.
    """
    logger.debug(f"Getting path for {command} on {hostname}")
    try:
        result = await connection.run(shlex.join(["command", "-v", command]), timeout=timeout)
    except asyncssh.Error as err:
        raise ConnectionError(
            f"Error when trying to locate command '{command}' on {connection.get_extra_info('username')}@{hostname}: {err}"
        )

    if result.exit_status == 0 and result.stdout:
        stdout = result.stdout.decode() if isinstance(result.stdout, bytes) else result.stdout
        return stdout.strip()

    raise FileNotFoundError(f"Unable to find command '{command}' on {connection.get_extra_info('username')}@{hostname}")


async def execute_command(
    command: Sequence[str],
    host: Host,
    encoding: str | None = "utf-8",
    *,
    description: CommandDescription | None = None,
    **kwargs,
) -> tuple[int, str | bytes, str | bytes]:
    """
    Execute a command locally or remotely.

    This is the main entry point for command execution. It routes the command
    to either local subprocess execution or remote SSH execution based on
    whether the host is LOCALHOST.

    Args:
        command: Command and arguments to execute. If the command is not an absolute path
                 it will be resolved to the full path before execution.
        host: Host to run the command on; LOCALHOST runs it locally
        encoding: Character encoding for stdout/stderr. Defaults to "utf-8".
            Set to None to receive raw bytes for commands that may output
            binary content.
        description: Optional description for the command audit record when executing a wrapper.
        **kwargs: Additional arguments (reserved for future use)

    Returns:
        Tuple of (return_code, stdout, stderr) where stdout and stderr are strings
        if encoding is not None, otherwise bytes.

    Raises:
        OSError: If a command cannot be found, started, or completed due to an OS error.

    Examples:
        # Local execution
        >>> returncode, stdout, stderr = await execute_command(["ls", "-la"], host=LOCALHOST)

        # Remote execution
        >>> returncode, stdout, stderr = await execute_command(
        ...     ["ls", "-la"],
        ...     host="server.example.com",
        ... )
    """
    # Get execution context, fail-closed if not set
    context = get_execution_context()
    if context is None:
        raise RuntimeError("No execution context set cannot execute commands")

    cmd_str = " ".join(command)

    if host != LOCALHOST:
        # Remote execution, check permissions
        if not context.allow_ssh_default and context.ssh_key_path is None:
            raise RuntimeError("Remote execution not allowed")

        logger.debug(f"Routing to remote execution: {host} | command={cmd_str}")
        return await _connection_manager.execute_remote(command, host, encoding=encoding, description=description)

    # Local execution,check permissions
    if not context.allow_local:
        raise RuntimeError("Local execution not allowed")

    logger.debug(f"LOCAL_EXEC: {cmd_str}")
    return await _execute_local(command, encoding=encoding, description=description)


async def execute_with_fallback(
    args: Sequence[str],
    fallback: Sequence[str] | None = None,
    *,
    host: Host,
    encoding: str | None = "utf-8",
    **kwargs,
) -> tuple[int, str | bytes, str | bytes]:
    """
    Execute a command with optional fallback if primary command fails.

    This function attempts to execute the primary command. If it fails
    (non-zero return code) and a fallback command is provided, it will
    attempt the fallback command.

    Args:
        args: Primary command and arguments to execute
        fallback: Optional fallback command if primary fails
        host: Host to run the command on; LOCALHOST runs it locally
        encoding: Character encoding for stdout/stderr. Defaults to "utf-8".
            Set to None to receive raw bytes for commands that may output
            binary content.
        description: Optional description for the command audit record when executing a wrapper.
        **kwargs: Additional arguments passed to execute_command

    Returns:
        Tuple of (return_code, stdout, stderr)

    Examples:
        # Try ss, fall back to netstat
        >>> returncode, stdout, stderr = await execute_with_fallback(
        ...     ["ss", "-tunap"],
        ...     fallback=["netstat", "-tunap"],
        ...     host="server.example.com"
        ... )
    """
    returncode, stdout, stderr = await execute_command(args, host=host, encoding=encoding, **kwargs)

    # If primary command failed and we have a fallback, try it
    if returncode != 0 and fallback:
        logger.debug(f"Primary command failed (exit={returncode}), trying fallback: {' '.join(fallback)}")
        returncode, stdout, stderr = await execute_command(fallback, host=host, encoding=encoding, **kwargs)

    return returncode, stdout, stderr


async def _execute_local(
    command: Sequence[str], encoding: str | None = "utf-8", *, description: CommandDescription | None = None
) -> tuple[int, str | bytes, str | bytes]:
    """
    Execute a command locally using subprocess.

    Args:
        command: Command and arguments to execute
        encoding: Character encoding for stdout/stderr. Defaults to "utf-8".
            Set to None to receive raw bytes.
        description: Optional description for the command audit record when executing a wrapper.

    Returns:
        Tuple of (return_code, stdout, stderr) where stdout and stderr are strings
        if encoding is not None, otherwise bytes.

    Raises:
        TimeoutError: If the command does not complete within ``CONFIG.command_timeout`` seconds.
    """
    with log_command_execution(shlex.join(command), LOCALHOST, description=description) as execution:
        bin = command[0]
        if not Path(bin).is_absolute():
            bin = get_bin_path(bin)

        full_command = [bin, *command[1:]]
        timeout = CONFIG.command_timeout
        logger.debug("Executing local command", extra={"command": shlex.join(full_command)})

        proc = await asyncio.create_subprocess_exec(
            *full_command,
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise TimeoutError(f"Command timed out after {timeout}s on localhost") from None

        return_code = proc.returncode if proc.returncode is not None else 0
        stdout = stdout_bytes if encoding is None else stdout_bytes.decode(encoding, errors="replace")
        stderr = stderr_bytes if encoding is None else stderr_bytes.decode(encoding, errors="replace")

        execution.set_exit_status(return_code)
        return return_code, stdout, stderr
