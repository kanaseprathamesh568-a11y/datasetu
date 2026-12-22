"""Entry point for Vercel. Serves the bundled survey."""

import sys
import traceback
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import FastAPI
from fastapi.responses import JSONResponse

app = FastAPI(title="DataSetu", version="2.0.0", redoc_url=None,
              description="Clean Indian government tables, check their districts against the Local Government Directory, "
                          "and use the result as an API.\n\nAn independent student project. Not a government service.")

try:
    from datasetu.router import build_app, load_bundled

    build_app(*load_bundled(), app=app)
except Exception:
    traceback.print_exc()  # goes to the Vercel log, not to visitors

    @app.get("/{path:path}")
    def unavailable(path: str = ""):
        return JSONResponse({"detail": "DataSetu couldn’t start. Try again in a few minutes."}, status_code=503)


class RestorePath:
    """vercel.json sends every request here with the real path in ?path=."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            pairs = urllib.parse.parse_qsl(scope.get("query_string", b"").decode("latin1"), keep_blank_values=True)
            path = next((v for k, v in pairs if k == "path"), None)
            if path is not None or scope["path"] in ("/api/index.py", "/api/index", "/api"):
                scope = dict(scope)
                scope["path"] = "/" + (path or "").lstrip("/")
                scope["raw_path"] = urllib.parse.quote(scope["path"]).encode("ascii")
                scope["query_string"] = urllib.parse.urlencode([(k, v) for k, v in pairs if k != "path"]).encode("ascii")
        await self.inner(scope, receive, send)


app.add_middleware(RestorePath)
