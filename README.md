# Website Knowledge Chat (local MVP)

An administrator adds an approved website under **Add Knowledge Sources**; a background worker
reads it with [Crawl4AI](https://github.com/unclecode/crawl4ai), splits it into contextualised
passages and indexes it; a customer asks questions in a **text** messenger and gets answers with
citations to the website passages.

> Status: work in progress — see [docs/IMPLEMENTATION_STATUS.md](docs/IMPLEMENTATION_STATUS.md).
> This is a local-only demo. The admin area has no authentication and is not a security boundary.

## Quick start (offline demo, no API key needed)

Prerequisites: Docker Desktop (Windows: WSL2 backend) and Python 3.10+ on the host for the task
runner (stdlib only).

```
copy .env.example .env          # Windows (PowerShell/cmd);  cp .env.example .env on macOS/Linux
python scripts/dev.py demo      # builds and starts everything incl. the fixture website
```

Open http://127.0.0.1:8080 (API docs: http://127.0.0.1:8080/api/v1/docs).

Stop without losing data: `python scripts/dev.py down`.

More commands: `python scripts/dev.py --help`. Full documentation follows in milestone 5.
