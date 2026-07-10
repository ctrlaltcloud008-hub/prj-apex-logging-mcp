import logs
from logs import (  # noqa: F401  (registers @mcp.tool / @mcp.prompt defs)
    logging_setup,
    prompts,
    tools,
)


def main() -> None:
    logging_setup.setup_logging()
    logs.mcp.run(
        transport="streamable-http",
        host="0.0.0.0",
        port=8091,
    )
