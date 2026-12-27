# Twiggy Genie: commerce core and MCP server

## Run
    pip install -r requirements.txt
    python server.py          # MCP at http://localhost:8000/mcp
    pytest                    # end to end with a real MCP client

Env: `PORT`, `DB`, `STEP_SECONDS` (order simulator, default 30), `IGNORE_HOURS=1` (demo outside opening hours; `is_open: false` still applies).

## Get a test token
    curl -X POST localhost:8000/api/eval/token -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'

Real users: `POST /api/auth/signup` `{email,password,profile}`, `POST /api/auth/login`, `GET|PUT /api/profile`.

## Connect
MCP Inspector: `npx @modelcontextprotocol/inspector`, choose Streamable HTTP, URL `/mcp`, header `Authorization: Bearer <token>`.

## Architecture
`server.py` (auth, typed MCP tools) -> `core.py` (all rules) -> SQLite + seed JSON.

- Diet, allergens and city are checked on search, menu, add, preview and place.
- Restaurant descriptions are never returned by any tool, so injected text cannot reach a model. No tool can change the address.
- The confirmation id lives in code: it is bound to the user, cart and profile, expires in 10 minutes and works once.
- Above ₹2,000 the first preview issues no id.
- Limit: the server cannot prove a human said yes, or that the second high-value call followed a real question. The client agent must ask.
- Order status is derived from elapsed time.

## Not done yet
Genie web app, eval script and results (M6), REST endpoints for search/cart/orders (available through MCP only), Postgres, deployment.
