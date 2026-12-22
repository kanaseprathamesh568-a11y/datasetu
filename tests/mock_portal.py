"""A stand-in website for testing the file watcher. All rows are made up."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Optional

from fastapi import FastAPI, Header, Response

app = FastAPI(title="Made-up portal")

# In-memory mutable portal state
class PortalState:
    def __init__(self):
        self.content_bytes = b"State,District,Spend\nKarnataka,Bengaluru Urban,500000\n"
        self.version_count = 1
        self.etag = f'"portal-v{self.version_count}-{int(time.time())}"'
        self.last_modified = datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")

    def mutate(self) -> str:
        """Simulate an upstream portal amendment by appending a new scheme spend record."""
        self.version_count += 1
        new_row = f"Karnataka,Mysuru,{self.version_count}00000\n"
        self.content_bytes += new_row.encode()
        self.etag = f'"portal-v{self.version_count}-{int(time.time())}"'
        self.last_modified = datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")
        return self.etag


state = PortalState()


@app.get("/health")
def health():
    return {
        "status": "online",
        "portal": "Made up",
        "current_etag": state.etag,
        "last_modified": state.last_modified,
        "bytes_size": len(state.content_bytes),
    }


@app.head("/portal/scheme_spend.csv")
def head_scheme_spend(if_none_match: Optional[str] = Header(None)):
    if if_none_match and if_none_match.strip() == state.etag:
        return Response(status_code=304)

    return Response(
        status_code=200,
        headers={
            "ETag": state.etag,
            "Last-Modified": state.last_modified,
            "Content-Type": "text/csv; charset=windows-1252",
            "Content-Length": str(len(state.content_bytes)),
        },
    )


@app.get("/portal/scheme_spend.csv")
def get_scheme_spend(if_none_match: Optional[str] = Header(None)):
    if if_none_match and if_none_match.strip() == state.etag:
        return Response(status_code=304)

    return Response(
        content=state.content_bytes,
        media_type="text/csv",
        headers={
            "ETag": state.etag,
            "Last-Modified": state.last_modified,
            "Content-Type": "text/csv; charset=windows-1252",
        },
    )


@app.post("/portal/mutate")
def mutate_portal_data():
    """Trigger an upstream data mutation to demonstrate live CDC sync."""
    new_etag = state.mutate()
    return {
        "status": "mutated",
        "version": state.version_count,
        "new_etag": new_etag,
        "last_modified": state.last_modified,
        "new_size_bytes": len(state.content_bytes),
    }
