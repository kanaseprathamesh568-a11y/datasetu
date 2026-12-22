"""The web API and the page that sits on top of it."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Type

import pyarrow as pa
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, create_model
from starlette.concurrency import run_in_threadpool
from starlette.middleware.gzip import GZipMiddleware

from datasetu import __version__
from datasetu.ask import EXAMPLES, SOURCE, AskEngine
from datasetu.clean import DATA, SAMPLES, apply_decisions, clean_bytes, describe
from datasetu.db import DatasetStore, SQLNotAllowed
from datasetu.normalizer import MATCHED, REJECTED, REVIEW, LGDGazetteer
from datasetu.sdk_generator import generate_python_sdk
from datasetu.security import (
    FetchRefused,
    HeadRequestMiddleware,
    RateLimitMiddleware,
    RequestSizeLimitMiddleware,
    SecurityHeadersMiddleware,
    fetch_public_file,
)

STATIC = Path(__file__).parent / "static"
MAX_UPLOAD = 4 * 1024 * 1024  # Vercel refuses request bodies above 4.5 MB
MAX_REPLY = 4 * 1024 * 1024


class SQLRequest(BaseModel):
    query: str = Field(..., description="One SELECT statement. The table is called dataset.", max_length=5000)


class AskRequest(BaseModel):
    question: str = Field(..., description="A question about the survey, in English", min_length=1, max_length=300)


class LinkRequest(BaseModel):
    url: str = Field(..., description="An https link on a .gov.in or .nic.in site", max_length=2000)


def _record_model(schema: List[Dict[str, str]]) -> Type[BaseModel]:
    """Build a response model from the table, so /docs shows the real columns."""
    fields: Dict[str, Any] = {}
    for i, col in enumerate(schema):
        kind = col["type"].lower()
        if "bool" in kind:
            py: Any = Optional[bool]
        elif "int" in kind:
            py = Optional[int]
        elif any(t in kind for t in ("float", "double", "decimal")):
            py = Optional[float]
        else:
            py = Optional[str]
        safe = re.sub(r"\W", "_", col["name"]).strip("_") or "field"
        if safe[0].isdigit() or safe in fields:
            safe = f"field_{i}_{safe}"
        fields[safe] = (py, Field(default=None, alias=col["name"], serialization_alias=col["name"]))
    return create_model("DatasetRecord", **fields)


def _attachment(content: bytes, media: str, name: str) -> Response:
    return Response(content, media_type=media, headers={"Content-Disposition": f'attachment; filename="{name}"'})


def _stem(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", Path(name).stem).strip("_") or "file"


def build_app(store: DatasetStore, source_info: Optional[Dict[str, Any]] = None, app: Optional[FastAPI] = None) -> FastAPI:
    """Add the routes for one loaded table to an app."""
    if app is None:
        app = FastAPI(title="DataSetu", version=__version__, redoc_url=None,
                      description="Clean Indian government tables, check their districts against the "
                                  "Local Government Directory, and use the result as an API.\n\n"
                                  "An independent student project. Not a government service.")

    app.add_middleware(GZipMiddleware, minimum_size=1000)
    app.add_middleware(HeadRequestMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(RateLimitMiddleware, max_requests=300, window_seconds=60)
    app.add_middleware(RequestSizeLimitMiddleware, max_bytes=MAX_UPLOAD)
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET", "POST"], allow_headers=["*"])

    gaz = LGDGazetteer.load()
    info = source_info or {}
    bundled = info.get("bundled", False)
    asker = AskEngine(store) if bundled else None
    record = _record_model(store.schema())
    meta_model = create_model("ResponseMeta", total=(int, ...), page=(int, ...), limit=(int, ...), pages=(int, ...),
                              version=(str, ...), query_ms=(float, ...))
    response_model = create_model("DataResponse", data=(List[record], ...), meta=(meta_model, ...))  # type: ignore[valid-type]

    def filters_from(request: Request) -> Dict[str, Any]:
        reserved = {"page", "limit", "sort", "fields", "q", "format"}
        found: Dict[str, Any] = {k: v for k, v in request.query_params.items() if k not in reserved and v != ""}
        # state=KA and state=Karnataka mean the same thing.
        if "state" in found:
            code, col = gaz.state_code(found["state"]), store.resolve_column("state")
            if code and col:
                table, _, _ = store.query_arrow(fields=[col], limit=50000)
                names = [s for s in table.column(0).unique().to_pylist() if s and gaz.state_code(s) == code]
                found["state"] = names or found["state"]
        return found

    # -- the page

    @app.get("/", include_in_schema=False)
    def page():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/health", tags=["About"])
    @app.get("/api/health", include_in_schema=False)
    def health():
        return {"status": "healthy", "version": store.version, "rows": store.query(limit=1).total,
                "columns": len(store.columns), "districts_in_directory": len(gaz.districts)}

    @app.get("/v1/source", tags=["About"], summary="Where the loaded table came from")
    def source():
        if bundled:
            return {**SOURCE, "bundled": True, "examples": EXAMPLES, "rows": store.query(limit=1).total}
        return {"bundled": False, "title": info.get("source", "Your file"), "rows": store.query(limit=1).total}

    @app.get("/v1/validation", tags=["About"], summary="How the output compares with other people's work")
    def validation():
        return json.loads((DATA / "validation.json").read_text(encoding="utf-8"))

    # -- clean

    @app.get("/v1/samples", tags=["Clean"], summary="Files you can try")
    def samples():
        return {"samples": [{"id": k, "title": s["title"], "about": s["about"], "real": s["real"]} for k, s in SAMPLES.items()]}

    async def cleaned(raw: bytes, name: str, content_type: str, fmt: str, decisions: str = ""):
        try:
            if fmt in ("csv", "parquet"):
                _, table, _ = await run_in_threadpool(clean_bytes, raw, name, content_type)
                table = apply_decisions(table, decisions)
                if fmt == "csv":
                    return _attachment(store.export_csv(table), "text/csv; charset=utf-8", f"{_stem(name)}_clean.csv")
                return _attachment(store.export_parquet(table), "application/octet-stream", f"{_stem(name)}_clean.parquet")
            return await run_in_threadpool(describe, raw, name, content_type)
        except ValueError as err:
            raise HTTPException(400, str(err)) from None
        except Exception:
            raise HTTPException(400, f"{name} couldn’t be read. Check that it’s a CSV, TSV or .xlsx file.") from None

    @app.get("/v1/clean/{sample_id}", tags=["Clean"], summary="Clean one of the sample files")
    async def clean_sample(sample_id: str, format: str = Query("json", pattern="^(json|csv|parquet)$")):
        s = SAMPLES.get(sample_id)
        if not s:
            raise HTTPException(404, f"There’s no sample called “{sample_id}”.")
        return await cleaned(s["file"].read_bytes(), s["file"].name, "", format)

    @app.post("/v1/clean", tags=["Clean"], summary="Clean a file you send as the request body. It isn't stored.")
    async def clean_upload(request: Request, filename: str = Query("upload.csv", max_length=200),
                           format: str = Query("json", pattern="^(json|csv|parquet)$"),
                           decisions: str = Query("", max_length=12000, pattern=r"^[0-9:,]*$",
                                                  description="Your choices for CSV or Parquet, like 7:157,12:")):
        raw = await request.body()
        if len(raw) > MAX_UPLOAD:
            raise HTTPException(413, "The file is larger than 4 MB.")
        return await cleaned(raw, Path(filename).name, "", format, decisions)

    @app.post("/v1/clean-link", tags=["Clean"], summary="Clean a file on a government site")
    async def clean_link(body: LinkRequest, format: str = Query("json", pattern="^(json|csv|parquet)$")):
        try:
            raw, kind = await run_in_threadpool(fetch_public_file, body.url, MAX_UPLOAD)
        except FetchRefused as err:
            raise HTTPException(403, str(err)) from None
        except ValueError as err:
            raise HTTPException(400, str(err)) from None
        except Exception:
            raise HTTPException(400, "The site didn’t respond. Download the file and upload it instead.") from None
        return await cleaned(raw, Path(body.url.split("?")[0]).name or "download.csv", kind, format)

    # -- check

    def check_one(name: str, state: Optional[str]) -> Dict[str, Any]:
        m = gaz.resolve(name, state)
        return {"query": name, "state_hint": state, "verdict": m.verdict, "resolved": m.verdict == MATCHED,
                "district_code": m.district_code, "canonical_name": m.canonical_name, "state_code": m.state_code,
                "state_name": m.state_name, "match_method": m.method, "match_score": m.score, "reason": m.review_reason,
                "candidates": m.candidates}

    @app.get("/v1/check", tags=["Check"], summary="Check one district name")
    def check(district: str = Query(..., max_length=120), state: Optional[str] = Query(None, max_length=80)):
        return check_one(district, state or None)

    @app.get("/v1/review", tags=["Check"], summary="Rows in the loaded table that need a person to decide")
    def review(limit: int = Query(200, ge=1, le=2000)):
        if "lgd_verdict" not in store.columns:
            return {"counts": None, "rows": []}
        cur = store.conn.cursor()
        counts = dict(cur.execute("SELECT lgd_verdict, count(*) FROM dataset GROUP BY 1").fetchall())
        rows = store.query(filters={"lgd_verdict": [REVIEW, REJECTED]}, sort="lgd_verdict", limit=limit).rows
        rows.sort(key=lambda r: r["lgd_verdict"] != REVIEW)
        return {"counts": {v: counts.get(v, 0) for v in (MATCHED, REVIEW, REJECTED)}, "rows": rows}

    @app.get("/v1/districts", tags=["Check"], summary="The district directory")
    def districts(state: Optional[str] = Query(None, description="State name or two-letter code"),
                  q: Optional[str] = Query(None, max_length=80, description="Part of a current or older name"),
                  limit: int = Query(1000, ge=1, le=1000), offset: int = Query(0, ge=0),
                  format: str = Query("json", pattern="^(json|csv)$")):
        found = gaz.districts
        if state:
            code = gaz.state_code(state)
            if code is None:
                raise HTTPException(400, f"“{state}” isn’t a state or union territory in the directory.")
            found = [d for d in found if d["state_code"] == code]
        if q:
            found = [d for d in found if any(q.lower() in n.lower() for n in [d["canonical_name"], *d["aliases"]])]
        part = found[offset:offset + limit]
        if format == "csv":
            table = pa.Table.from_pylist([{**d, "aliases": "; ".join(d["aliases"])} for d in part])
            return _attachment(store.export_csv(table) if part else b"", "text/csv; charset=utf-8", "lgd_districts.csv")
        return {"meta": {**gaz.metadata, "total": len(found), "limit": limit, "offset": offset}, "districts": part}

    @app.get("/v1/boundaries", tags=["Check"], summary="Simplified district boundaries as GeoJSON")
    def boundaries():
        return FileResponse(DATA / "districts.geojson", media_type="application/geo+json",
                            headers={"Cache-Control": "public, max-age=86400"})

    # -- use the data

    @app.get("/v1/data", tags=["Data"], summary="Rows, with filters, sorting, search and exports",
             responses={200: {"model": response_model}})
    def data(request: Request, page: int = Query(1, ge=1), limit: int = Query(50, ge=1, le=50000),
             sort: Optional[str] = Query(None, description="A column name. Put - in front for high to low."),
             fields: Optional[str] = Query(None, max_length=1000, description="Column names, separated by commas"),
             q: Optional[str] = Query(None, max_length=256, description="Search every column"),
             format: str = Query("json", pattern="^(json|csv|parquet|ndjson)$")):
        try:
            table, total, ms = store.query_arrow(filters_from(request), sort, page, limit,
                                                 fields.split(",") if fields else None, q)
        except ValueError as err:
            raise HTTPException(400, str(err)) from None
        if format == "csv":
            return _attachment(store.export_csv(table), "text/csv; charset=utf-8", "datasetu.csv")
        if format == "parquet":
            return _attachment(store.export_parquet(table), "application/octet-stream", "datasetu.parquet")
        if format == "ndjson":
            return Response(store.export_ndjson(table.to_pylist()), media_type="application/x-ndjson")
        return {"data": table.to_pylist(), "meta": {"total": total, "page": page, "limit": limit,
                "pages": max(1, -(-total // limit)), "version": store.version, "query_ms": ms}}

    @app.get("/v1/data/summary", tags=["Data"], summary="Column statistics, or one column grouped by another")
    def summary(group_by: Optional[str] = Query(None), metric: Optional[str] = Query(None, description="Like avg:stunted_pct")):
        try:
            return {**store.summary(group_by, metric), "version": store.version}
        except ValueError as err:
            raise HTTPException(400, str(err)) from None

    @app.get("/v1/geojson", tags=["Data"], summary="Rows as points, one per matched district")
    def geojson(request: Request, limit: int = Query(1000, ge=1, le=5000)):
        try:
            rows = store.query(filters_from(request), limit=limit).rows
        except ValueError as err:
            raise HTTPException(400, str(err)) from None
        placed = [(gaz.by_code[r["lgd_district_code"]], r) for r in rows if r.get("lgd_district_code") in gaz.by_code]
        body = {"type": "FeatureCollection", "features": [
            {"type": "Feature", "geometry": {"type": "Point", "coordinates": [d["longitude"], d["latitude"]]}, "properties": r}
            for d, r in placed]}
        return JSONResponse(body, media_type="application/geo+json")

    @app.get("/v1/schema", tags=["Data"], summary="Column names and types")
    def schema():
        return {"version": store.version, "columns": store.schema(), "record_schema": record.model_json_schema()}

    @app.get("/v1/report", tags=["Data"], summary="What was changed when the table was loaded")
    def report():
        r = store.report
        return r.summary_dict() if hasattr(r, "summary_dict") else r or {}

    @app.get("/v1/changelog", tags=["Data"], summary="Versions of the loaded table")
    def changelog():
        return {"current_version": store.version, "history": store.changelog()}

    @app.post("/v1/sql", tags=["Data"], summary="Run one read-only SELECT on the table called dataset")
    def sql(body: SQLRequest):
        try:
            result = store.execute_sql(body.query)
        except SQLNotAllowed as err:
            raise HTTPException(403, str(err)) from None
        except ValueError as err:
            raise HTTPException(400, str(err)) from None
        text = json.dumps(result, default=str, ensure_ascii=False)
        if len(text) > MAX_REPLY:
            raise HTTPException(400, "The result is too large. Select fewer columns or rows.")
        return Response(text, media_type="application/json")

    @app.post("/v1/ask", tags=["Data"], summary="Ask about the survey in plain words")
    def ask(body: AskRequest):
        if asker is None:
            raise HTTPException(404, "Questions only work on the bundled survey. Use /v1/sql on your own file.")
        return asker.ask(body.question)

    @app.get("/v1/sdk/python", tags=["Data"], summary="A small typed Python client")
    def python_client():
        return _attachment(generate_python_sdk(app.openapi()).encode(), "text/x-python; charset=utf-8", "datasetu_client.py")

    app.state.store = store
    return app


def load_bundled() -> tuple[DatasetStore, Dict[str, Any]]:
    """Load the survey that ships with the package."""
    path = SAMPLES["nfhs-5"]["file"]
    _, table, report = clean_bytes(path.read_bytes(), path.name)
    store = DatasetStore("nfhs-5")
    store.load(table, report)
    return store, {"bundled": True}


__all__ = ["build_app", "load_bundled"]
