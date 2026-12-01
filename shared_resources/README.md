# Shared Resource catalog

A catalog of CU Anschutz research cores / Shared Resources (SRs), annotated by
their relationship to the CU Cancer Center, and an MCP server that answers
questions about services, instruments, staff, prices and locations.

| File | What |
|---|---|
| `scrape.py` | Rebuilds `catalog.json` and `pages.jsonl` (about 5 min) |
| `catalog.json` | One record per core: name, mission, services, categories, staff, location, website, RRIDs, `cancer_center` |
| `pages.jsonl` | Crawled text of each core's website, one level deep: instruments, rates, people, hours |
| `catalog.py` | Search and lookup functions (stdlib only); `python catalog.py` runs a self-check |
| `server.py` | MCP server (stdio) exposing `list_shared_resources`, `search_shared_resources`, `get_shared_resource` |

## Sources

- <https://researchcores.cuanschutz.edu/>: the campus directory (54 cores), one structured page per core. Records get the id `rc-<coreId>`.
- <https://medschool.cuanschutz.edu/colorado-cancer-center/research/shared-resources>: the Cancer Center's list of 12 SRs. This list decides the Cancer Center annotation. A CC SR with no directory entry (Population Health) gets its own record with the id `cc-<slug>`.

researchcores.cuanschutz.edu resets connections from onclappc02, so for that host `fetch()` goes through the `r.jina.ai` reader.

## `cancer_center.status`

- `operated`: the core is on the Cancer Center's SR list and has a page on the CC site (for example Flow Cytometry, Genomics, Pathology, or D3SR).
- `affiliated`: the core is on the CC list but its site belongs to another campus unit (Mass Spectrometry, Structural Biology, HI3). It serves CC members and counts as a CC SR, but someone else runs it.
- `none`: the core is not on the CC list.

The `operated` / `affiliated` split is a heuristic based on where each core's pages are hosted. `cancer_center.cc_shared_resource` names the CC SR a core belongs to. For example, the three PSR directory entries all map to "Pathology".

## Use

```bash
uv run python shared_resources/scrape.py            # refresh
uv run --extra sr python shared_resources/server.py # MCP over stdio
# streamable HTTP at http://100.74.53.55:8765/mcp (no auth: bind the tailnet IP only)
MCP_ALLOWED_HOSTS=onclappc02.tail892754.ts.net \
  uv run --extra sr python shared_resources/server.py --http 100.74.53.55:8765
```

MCP client config (Claude Desktop / pi / Claude Code):

```json
{"mcpServers": {"cu-shared-resources": {
  "command": "uv",
  "args": ["run", "--directory", "/path/to/cu-research-intelligence", "--extra", "sr",
           "python", "shared_resources/server.py"]}}}
```

## Linking to publications

Each CC SR lists its RRID (`rrids`, for example `SCR_022035` for Flow Cytometry) and asks users to acknowledge P30CA046934. These are the join keys for finding works that used an SR.
