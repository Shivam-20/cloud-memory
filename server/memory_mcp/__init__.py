"""memory-mcp: global, searchable memory for all LLMs.

MongoDB Atlas = search index. Cloudflare R2 = .md content store.
One shared core backs both the MCP server and the CLI.
"""

__version__ = "0.1.0"
