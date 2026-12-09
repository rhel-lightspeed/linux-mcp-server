"""Settings for linux-mcp-server"""

import logging
import os
import sys

from pathlib import Path
from typing import Annotated
from typing import Any

from pydantic import AnyHttpUrl
from pydantic import BeforeValidator
from pydantic import Field
from pydantic import model_validator
from pydantic import SecretStr
from pydantic_settings import BaseSettings
from pydantic_settings import SettingsConfigDict

from linux_mcp_server.utils.enum import StrEnum


logger = logging.getLogger(__name__)


class Transport(StrEnum):
    stdio = "stdio"
    http = "http"
    streamable_http = "streamable-http"


class LogOutput(StrEnum):
    files = "files"
    stdout = "stdout"
    stderr = "stderr"


class LogLevel(StrEnum):
    DEFAULT = "DEFAULT"
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


class LogFormat(StrEnum):
    text = "text"
    json = "json"


class Toolset(StrEnum):
    """Enumeration of available toolsets."""

    FIXED = "fixed"
    RUN_SCRIPT = "run_script"
    BOTH = "both"


# Values that systemd and the common container runtimes set 'container' to.
CONTAINER_ENV_VARS = [
    "openvz",
    "lxc",
    "lxc-libvirt",
    "systemd-nspawn",
    "docker",
    "podman",
    "rkt",
    "wsl",
    "proot",
    "pouch",
]


class HostMode(StrEnum):
    """Where tools are allowed to run."""

    LOCAL_ONLY = "local-only"
    REMOTE_ONLY = "remote-only"
    ANY = "any"


def default_host_mode() -> HostMode:
    """Allow local execution only where it would tell the user anything useful.

    A container sees its own filesystem, process table and units rather than the
    host's, and local execution isn't implemented for anything but Linux. In both
    cases the only meaningful answers come from a remote host, so don't offer the
    model a choice it cannot use.
    """
    if sys.platform != "linux" or os.environ.get("container") in CONTAINER_ENV_VARS:
        return HostMode.REMOTE_ONLY

    return HostMode.ANY


class ReasoningEffort(StrEnum):
    """Reasoning effort levels for the gatekeeper model."""

    NONE = "none"
    MINIMAL = "minimal"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    XHIGH = "xhigh"


class GatekeeperProvider(StrEnum):
    """LLM provider for the gatekeeper model."""

    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    GEMINI = "gemini"
    OPENROUTER = "openrouter"
    VERTEX_AI = "vertex_ai"


class AuthProvider(StrEnum):
    """Authentication provider types."""

    GOOGLE = "google"
    GITHUB = "github"
    JWT = "jwt"
    INTROSPECTION = "introspection"


class GoogleAuthConfig(BaseSettings):
    """Google OAuth authentication configuration."""

    client_id: str
    client_secret: SecretStr


class GitHubAuthConfig(BaseSettings):
    """GitHub OAuth authentication configuration."""

    client_id: str
    client_secret: SecretStr


class JWTAuthConfig(BaseSettings):
    """JWT authentication configuration."""

    jwks_uri: str
    issuer: str
    audience: str | None = None


class IntrospectionAuthConfig(BaseSettings):
    """Token introspection authentication configuration."""

    introspection_url: str
    issuer: str
    client_id: str
    client_secret: SecretStr
    timeout_seconds: int = 10


class AuthConfig(BaseSettings):
    """Authentication configuration."""

    provider: AuthProvider | None = None
    google: GoogleAuthConfig | None = None
    github: GitHubAuthConfig | None = None
    jwt: JWTAuthConfig | None = None
    introspection: IntrospectionAuthConfig | None = None


def parse_cost(v: Any) -> Any:
    if isinstance(v, str):
        try:
            parts = v.split(":")
            return (float(parts[0]), float(parts[1]))
        except ValueError:
            raise ValueError("Cost must be formatted as '<float>:<float>'")
    elif not (v is None or (isinstance(v, tuple) and len(v) == 2 and all(isinstance(vv, (int, float)) for vv in v))):
        # This produces clearer errors if the input is just a single float, compared
        # to using the default Pydantic validation
        raise ValueError("Cost must be formatted as '<float>:<float>'")
    return v


def parse_unset(v: Any) -> Any:
    if isinstance(v, str) and v.strip().lower() == "unset":
        return None
    return v


class OpenAIGatekeeperConfig(BaseSettings):
    """OpenAI gatekeeper provider configuration."""

    base_url: str | None = None
    template_kwargs: dict[str, Any] = Field(default_factory=dict)


class AnthropicGatekeeperConfig(BaseSettings):
    """Anthropic gatekeeper provider configuration."""

    base_url: str | None = None


class OpenRouterGatekeeperConfig(BaseSettings):
    """OpenRouter gatekeeper provider configuration."""

    base_url: str | None = None
    quantization: str | None = None
    template_kwargs: dict[str, Any] = Field(default_factory=dict)


class VertexAIGatekeeperConfig(BaseSettings):
    """Vertex AI gatekeeper provider configuration."""

    project: str | None = None
    location: str | None = None
    base_url: str | None = None


class GatekeeperConfig(BaseSettings):
    """Gatekeeper Model configuration"""

    provider: GatekeeperProvider
    model: str
    reasoning_effort: Annotated[ReasoningEffort | None, BeforeValidator(parse_unset)] = None
    structured_output: bool = True
    temperature: Annotated[float | None, BeforeValidator(parse_unset)] = None
    cost: Annotated[tuple[float, float] | None, BeforeValidator(parse_cost)] = None

    anthropic: AnthropicGatekeeperConfig | None = None
    openai: OpenAIGatekeeperConfig | None = None
    openrouter: OpenRouterGatekeeperConfig | None = None
    vertex_ai: VertexAIGatekeeperConfig | None = None


class RedactionConfig(BaseSettings):
    """Redaction configuration."""

    enabled: bool = True
    rules_path: Path | None = None


class Config(BaseSettings):
    # The '_' is required in the env_prefix, otherwise, pydantic would
    # interpret the prefix as LINUX_MCPLOG_DIR, instead of LINUX_MCP_LOG_DIR
    model_config = SettingsConfigDict(
        env_prefix="LINUX_MCP_",
        env_nested_delimiter="__",
        env_ignore_empty=True,
        cli_hide_none_type=True,
        cli_implicit_flags=True,
        cli_kebab_case=True,
        # Only parse CLI args when running linux-mcp-server itself, not when
        # importing the module for other scripts (like eval scripts)
        cli_parse_args=sys.argv[0].endswith("linux-mcp-server"),
    )

    # FIXME: When the next version of pydantic-settings is released, change this
    # to CliToggleFlag in order to remove the '--no-' option.
    # https://github.com/pydantic/pydantic-settings/pull/717/changes
    version: bool = False

    # Commands for checking redaction rules, run by linux_mcp_server.redaction.cli
    redact_list: bool = Field(default=False, description="List the active redaction rules and exit")
    redact_test: bool = Field(
        default=False, description="Redact standard input, showing the rules that matched, and exit"
    )

    user: str = ""
    transport: Transport = Transport.stdio
    host: str = "127.0.0.1"
    port: int = 8000
    path: str = "/mcp"
    base_url: AnyHttpUrl | None = None
    tls_cert: Path | None = None
    tls_key: Path | None = None

    # Logging configuration
    log_output: LogOutput = LogOutput.files
    log_format: LogFormat = LogFormat.text
    log_dir: Path = Path.home() / ".local" / "share" / "linux-mcp-server" / "logs"
    log_level: Annotated[
        LogLevel, BeforeValidator(lambda value: value.upper() if isinstance(value, str) else value)
    ] = LogLevel.DEFAULT
    log_retention_days: int = 10

    # Log file access control
    allowed_log_paths: str | None = None

    # Storage tool safety limits
    max_file_read_bytes: int = Field(default=1024 * 1024, ge=1)

    # SSH configuration
    ssh_key_path: Path | None = None
    key_passphrase: SecretStr = SecretStr("")
    search_for_ssh_key: bool = False

    # Seconds between SSH keepalive probes; a peer that misses three in a row is
    # treated as dead, so a silently dropped connection fails instead of hanging.
    ssh_keepalive_interval: int = Field(default=15, ge=1)
    # Seconds an unused pooled SSH connection stays open before it is closed
    ssh_idle_timeout: int = Field(default=300, ge=1)

    # SSH host key verification (security)
    verify_host_keys: bool = True
    known_hosts_path: Path | None = None  # Custom path to known_hosts file

    # What tools are available
    toolset: Toolset = Toolset.FIXED

    # Where tools are allowed to run
    host_mode: HostMode = Field(default_factory=default_host_mode)

    # Required when toolset is run_script or both (provider and model are mandatory on GatekeeperConfig)
    gatekeeper: GatekeeperConfig | None = None

    # Command execution timeout (applies to both local and remote commands)
    command_timeout: int = 30  # Timeout in seconds; prevents hung commands

    # Indicate mcp-app compatibility
    use_mcp_apps: bool | None = None

    # Force all scripts to require confirmation (even readonly ones)
    always_confirm_scripts: bool = False

    # Authentication configuration
    auth: AuthConfig | None = None

    # Authorization policy path
    policy_path: Path | None = None

    # Redaction of sensitive values in tool output
    redaction: RedactionConfig = Field(default_factory=RedactionConfig)

    @property
    def effective_known_hosts_path(self) -> Path:
        """Return the known_hosts path, using default ~/.ssh/known_hosts if not configured."""
        return self.known_hosts_path or Path.home() / ".ssh" / "known_hosts"

    @property
    def effective_base_url(self) -> str:
        """Return the public URL, falling back to the listener's scheme and address."""
        if self.base_url is not None:
            return str(self.base_url)
        scheme = "https" if self.tls_cert is not None else "http"
        return f"{scheme}://{self.host}:{self.port}"

    @property
    def transport_kwargs(self) -> dict[str, Any]:
        # setup_logging() owns logging, including FastMCP and Uvicorn. Passing a
        # log_level to FastMCP would reinstall its separate stderr handlers.
        result: dict[str, Any] = {}
        if self.transport in {Transport.http, Transport.streamable_http}:
            result["host"] = self.host
            result["port"] = self.port
            result["path"] = self.path
            uvicorn_config: dict[str, Any] = {"log_config": None}
            result["uvicorn_config"] = uvicorn_config
            if self.tls_cert is not None and self.tls_key is not None:
                uvicorn_config.update(
                    {
                        "ssl_certfile": str(self.tls_cert),
                        "ssl_keyfile": str(self.tls_key),
                    }
                )

        return result

    @model_validator(mode="after")
    def validate_log_output(self) -> "Config":
        if self.log_output == LogOutput.stdout and self.transport == Transport.stdio:
            raise ValueError("stdout logging is incompatible with stdio transport; use --log-output=stderr instead")
        return self

    @model_validator(mode="after")
    def validate_tls_config(self) -> "Config":
        if (self.tls_cert is None) != (self.tls_key is None):
            raise ValueError("tls_cert (LINUX_MCP_TLS_CERT) and tls_key (LINUX_MCP_TLS_KEY) must be set together")
        if self.tls_cert is not None and self.transport == Transport.stdio:
            raise ValueError("TLS requires the http or streamable-http transport")
        return self

    @model_validator(mode="after")
    def validate_gatekeeper_config(self):
        if self.toolset != Toolset.FIXED and self.gatekeeper is None:
            raise ValueError(
                "gatekeeper.provider (LINUX_MCP_GATEKEEPER__PROVIDER) and "
                "gatekeeper.model (LINUX_MCP_GATEKEEPER__MODEL) must be set when "
                f"toolset is {self.toolset.value!r}"
            )
        return self

    @model_validator(mode="before")
    @staticmethod
    def handle_deprecated_aliases(data: Any) -> Any:
        if isinstance(data, dict):
            old_value = os.environ.get("LINUX_MCP_GATEKEEPER_MODEL")
            if old_value is not None:
                logger.warning(
                    "LINUX_MCP_GATEKEEPER_MODEL is deprecated. Please use LINUX_MCP_GATEKEEPER__MODEL instead.",
                )

                gatekeeper_data = data.setdefault("gatekeeper", {})
                if isinstance(gatekeeper_data, dict) and "model" not in gatekeeper_data:
                    gatekeeper_data["model"] = old_value

        return data


CONFIG = Config()
