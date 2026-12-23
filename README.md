# Countersign

A multi-tenant MCP server for payment operations. The agent proposes, policy decides, a verified human countersigns.

**Status: milestone 0.** This proves sign-in and browser approval work. There is one tool, demo data in memory, and no real money. The full design is in [SPEC.md](SPEC.md).

## Run it

```bash
uv sync
uv run python scripts/dev.py
```

This starts the server on `localhost:8000` and a demo sign-in service on `localhost:9000`. Then, with Claude Code:

```bash
claude mcp add --transport http countersign http://localhost:8000/mcp
```

Ask Claude to "execute proposal prop_demo_1". It cannot finish until you approve in your browser.

## Check it

```bash
uv run pytest -n auto
uv run ruff check . && uv run mypy
```

Tests run both services over real HTTP. They cover the whole sign-in and approval flow, plus forged forms, stolen links, wrong tokens and attempts to make the server fetch private addresses.

To put it online, see [docs/deploy.md](docs/deploy.md).
