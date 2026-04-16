# Server Folder

This folder contains the API server and scraper scripts used to import Product Hunt, Toolify, and MCP Directory data into PostgreSQL or SQLite.

## Files

- `server.py`: FastAPI app with `/tools`, `/skills`, `/health`, and `/debug/db`
- `producthunt.py`: Product Hunt scraper
- `toolify.py`: Toolify scraper
- `mcp_directory.py`: MCP Directory scraper
- `requirements.txt`: Python dependencies for the server runtime
- `.env.example`: sample environment variables
- `command.mdx`: example commands

## Setup

```bash
cd server
cp .env.example .env
pip install -r requirements.txt
python3 server.py --host 0.0.0.0 --port 8000
```

## Uvicorn

From the project root:

```bash
uvicorn server.server:app --host 0.0.0.0 --port 8000
```
# scraper-pro
