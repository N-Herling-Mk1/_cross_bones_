"""
===============================================================================
   CROSSBONES · xb_mcp.py  (MCP server: the CROSSBONES tools for any MCP client)
   ---------------------------------------------------------------------------
   Serves every tool in xb_tools.TOOLS over MCP (stdio). Free, local.
     pip install mcp        (works with mcp 1.x and 2.x)

   Claude Desktop: Settings > Developer > Edit Config, add (use your real paths,
   with doubled backslashes) and restart Claude Desktop:

     "mcpServers": {
       "crossbones": {
         "command": "py",
         "args": ["C:\\\\...\\\\CROSSBONES\\\\tools\\\\xb_mcp.py",
                  "--data", "C:\\\\...\\\\CROSSBONES\\\\tools\\\\crossbones_data"]
       }
     }

   Then ask Claude things like "use crossbones: find three tracks between Rob Zombie
   and dark outlaw country I don't own, vet them, and add them as picks".

   Every call is logged to <data>/log/events.jsonl like the scripts. Live API calls
   are capped per server session by XB_MAX_CALLS (default 60).
   Note: stdio servers must not print to stdout; status goes to stderr.
===============================================================================
"""

import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import xb_tools  # noqa: E402


def build_server(data_dir):
    try:                                     # mcp 2.x renamed FastMCP to MCPServer
        from mcp.server.mcpserver import MCPServer as Server
    except ImportError:                      # mcp 1.x
        from mcp.server.fastmcp import FastMCP as Server
    xb_tools.init(data_dir, script="xb_mcp")
    server = Server("crossbones")
    for fn in xb_tools.TOOLS:
        def make(f):
            def wrapper(**kwargs):
                return xb_tools.call(f.__name__, kwargs)   # logged, errors returned not raised
            wrapper.__name__, wrapper.__doc__ = f.__name__, f.__doc__
            wrapper.__signature__ = __import__("inspect").signature(f)
            wrapper.__annotations__ = dict(f.__annotations__)
            return wrapper
        server.tool()(make(fn))
    return server


def main():
    ap = argparse.ArgumentParser(description="CROSSBONES MCP server (stdio)")
    ap.add_argument("--data", default=os.path.join(HERE, "crossbones_data"),
                    help="data folder (default: crossbones_data next to this script)")
    ap.add_argument("--list", action="store_true", help="print the tool list and exit")
    a = ap.parse_args()
    if a.list:
        for s in xb_tools.schemas():
            f = s["function"]
            print(f"{f['name']:<16} {', '.join(f['parameters']['properties'])}")
        return 0
    server = build_server(os.path.abspath(a.data))
    print(f"crossbones MCP server · data {os.path.abspath(a.data)} · {len(xb_tools.TOOLS)} tools", file=sys.stderr)
    server.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
