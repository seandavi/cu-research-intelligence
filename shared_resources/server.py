"""MCP server over the CU Anschutz Shared Resource catalog.

uv run --extra sr python shared_resources/server.py      # stdio transport
"""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import MCPServer

sys.path.insert(0, str(Path(__file__).parent))
import catalog  # noqa: E402

CC = Literal["operated", "affiliated", "none"]

mcp = MCPServer(
    "cu-shared-resources",
    instructions=(
        "Catalog of CU Anschutz research cores / Shared Resources (SRs), scraped from "
        "researchcores.cuanschutz.edu and the CU Cancer Center SR pages. cancer_center.status: "
        "'operated' = a CU Cancer Center Shared Resource run through the Cancer Center; "
        "'affiliated' = listed as a Cancer Center SR but hosted/run by another campus unit; "
        "'none' = not on the Cancer Center list. Use search for questions about services, "
        "instruments, people or prices, then get_shared_resource(include_page_text=True) for "
        "detail. Staff in the directory record can disagree with the core's own website "
        "text; prefer the website pages and say when they conflict. Cite the website URL; "
        "data is a scrape and may be stale."
    ),
)


@mcp.tool()
def list_shared_resources(cancer_center: CC | None = None, category: str | None = None) -> list:
    """List cores, optionally filtered by Cancer Center status or a category substring
    (e.g. 'Imaging', 'Genomics', 'Animal Models')."""
    return catalog.list_resources(cancer_center, category)


@mcp.tool()
def search_shared_resources(query: str, cancer_center: CC | None = None, limit: int = 10) -> list:
    """Keyword search across core descriptions, staff, and crawled website text
    (instruments, services, prices, hours). Returns best matches with matching lines."""
    return catalog.search(query, cancer_center, limit)


@mcp.tool()
def get_shared_resource(id: str, include_page_text: bool = False) -> dict:
    """Full record for one core by id (e.g. 'rc-1'): staff, location, contact, RRIDs,
    categories. include_page_text=True adds the crawled text of its website pages."""
    return catalog.get_resource(id, include_page_text) or {"error": f"no core {id!r}"}


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--http":
        from mcp.server.transport_security import TransportSecuritySettings

        host, port = sys.argv[2].rsplit(":", 1)
        # DNS-rebinding check: accept the bind IP and this machine's tailnet names.
        # Extra names (e.g. the MagicDNS name) via MCP_ALLOWED_HOSTS, comma-separated.
        names = [host, "localhost", "127.0.0.1", socket.gethostname()]
        names += [n for n in os.environ.get("MCP_ALLOWED_HOSTS", "").split(",") if n]
        allowed = [f"{n}:{port}" for n in names]
        mcp.run(
            "streamable-http",
            host=host,
            port=int(port),
            transport_security=TransportSecuritySettings(allowed_hosts=allowed),
        )
    else:
        mcp.run()
