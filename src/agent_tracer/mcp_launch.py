"""The `agent-tracer-mcp` command. The MCP SDK is an extra, not a core dependency (it brings pydantic and starlette, and the
guard's hook runs on every tool call, so the core stays light); this checks it is there and, when it is not, says how to
start the server with it. The server itself is in `mcp_server`."""

from __future__ import annotations

import sys

PIN = "mcp>=2.3.0"  # the `mcp` extra in pyproject.toml holds the same pin (a test checks)
MISSING = f"""agent-tracer-mcp needs the `mcp` package, which is an extra. Start it with:

  uvx --from git+https://github.com/gb369rtl/agent-tracer --with "{PIN}" agent-tracer-mcp

or install it with the extra:

  pip install "agent-tracer[mcp]"
"""


def main(argv: list[str] | None = None) -> int:
    try:
        import mcp  # noqa: F401
    except ImportError:
        print(MISSING, file=sys.stderr, end="")
        return 2
    from .mcp_server import main as serve

    return serve(argv)


if __name__ == "__main__":
    raise SystemExit(main())
