# Twiggy Genie

Twiggy Genie serves the food-ordering website and MCP server from one Python process and one URL.

## Run on Windows PowerShell

From the project folder:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
notepad .env
```

Add your own Gemini settings to `.env` in Notepad (do not share or commit this file):

```text
GEMINI_API_KEY=your_key_here
GEMINI_MODEL=gemini-4-neon
```

If Notepad asks how to save the file, use **Save as type: All files** and the exact file name `.env` (not `.env.txt`).
`GEMINI_MODEL` is optional; it defaults to `gemini-4-neon`. To set them only for the current PowerShell window instead, run:

```powershell
$env:GEMINI_API_KEY = "your_key_here"
$env:GEMINI_MODEL = "gemini-4-neon"
```

Start the app:

```powershell
.\.venv\Scripts\python.exe server.py
```

Open **http://localhost:8000**. Sign up with your diet, allergens, city, budget and delivery address. The website has sign-up, login, profile and Genie chat pages. The same process continues to expose MCP at `http://localhost:8000/mcp`.

To stop the server, press **Ctrl+C** in PowerShell.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

The end-to-end test starts a local server, checks that all eight MCP tools and the evaluation token endpoint work, and verifies the website assets and API authentication.

## Existing API and MCP

- `POST /api/auth/signup` with `{email,password,profile}`
- `POST /api/auth/login` with `{email,password}`
- `GET|PUT /api/profile`, `GET /api/cart`, and `GET /api/orders/{order_id}` require `Authorization: Bearer <token>`
- `POST /api/eval/token` remains open by contract and creates a new empty user.
- MCP Inspector: select Streamable HTTP, URL `/mcp`, and header `Authorization: Bearer <token>`.

To launch MCP Inspector, run `npx @modelcontextprotocol/inspector` in another PowerShell window.

## Safety and behavior

- Diet and allergens disclosed in chat are retained as account-level restrictions and are enforced by the shared Python commerce rules, including direct MCP calls.
- Restaurant descriptions are never returned to the model; they are untrusted catalog text.
- The cart preview is always visible in the chat panel. The chat server blocks placing an order unless a preview was shown in an earlier turn and the user says yes in a later message.
- Above ₹2,000, Genie first asks the user to confirm the amount. It then shows a fresh preview and requires another later yes before placing the order.
- Preview confirmation IDs remain bound to the current user/cart/profile, expire after 10 minutes, and work once.
- “Make it two” sets the selected dish quantity to two. “Something less spicy” asks Genie to search at a lower spice level. Unclear requests get one clarifying question.
- Order status is derived from elapsed time (`STEP_SECONDS`, default 30). `IGNORE_HOURS=1` allows demos outside restaurant hours; restaurants marked closed remain closed.

The website needs a valid Gemini API key to answer chat messages. Auth, profiles, MCP tools, the catalog and order simulator can still be used without it.
