"""Main entry point for the Linux MCP Server."""

import logging
import sys

from linux_mcp_server import __version__
from linux_mcp_server.config import CONFIG
from linux_mcp_server.config import LogOutput
from linux_mcp_server.logging_config import setup_logging
from linux_mcp_server.redaction import cli as redaction_cli


def cli():
    """Console script entry point for the Linux MCP Server."""

    if CONFIG.version:
        print(__version__)  # noqa: T201
        sys.exit(0)

    if CONFIG.redact_list or CONFIG.redact_test:
        sys.exit(redaction_cli.run(CONFIG))

    # Imported only now, because importing the server sets it up, and the commands above
    # should be able to report a bad redaction rules file rather than fail on it.
    from linux_mcp_server import server

    setup_logging()

    # Keep the package logger name when invoked with python -m (__name__ is __main__).
    logger = logging.getLogger("linux_mcp_server")
    startup_message = f"Running Linux MCP Server {__version__}. Press Ctrl+C, Enter to stop the server."
    logger.info(startup_message)
    if CONFIG.log_output == LogOutput.files:
        # Log records don't go to stderr in files mode, but whoever started the
        # server should still see that it is running.
        sys.stderr.write(f"{startup_message}\n")

    try:
        # FastMCP.run() creates its own event loop, don't use asyncio.run()
        server.main()
    except KeyboardInterrupt:
        logger.debug("Linux MCP Server stopped by user")
        sys.exit(0)
    except Exception as e:
        logger.critical(f"Fatal error in Linux MCP Server: {e}", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    cli()
