"""The datasetu command."""

from __future__ import annotations

import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

import typer
import uvicorn
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from datasetu import __version__
from datasetu.cdc import CDCWorker
from datasetu.clean import repairs
from datasetu.db import DatasetStore
from datasetu.normalizer import normalize
from datasetu.router import build_app, load_bundled
from datasetu.sdk_generator import generate_sdk
from datasetu.sniffer import sniff

app = typer.Typer(name="datasetu", no_args_is_help=True,
                  help="Clean Indian government tables, check their districts and serve them as an API.")
console = Console()
SOURCE_HELP = "A .csv, .tsv or .xlsx file, or a link to one"


def _fail(err: Exception) -> None:
    console.print(Panel(str(err), title="Couldn’t do that", border_style="red"))
    raise typer.Exit(code=1)


def _read(source: str):
    sniffed = sniff(source)
    table, report = normalize(sniffed.table, encoding=sniffed.encoding, header_row_index=sniffed.header_row_index,
                              preamble_rows_stripped=sniffed.preamble_rows_stripped)
    return sniffed, table, report


def _load(source: str):
    sniffed, table, report = _read(source)
    store = DatasetStore()
    store.load(table, report)
    return sniffed, store, report


@app.command()
def version():
    """Show the version."""
    console.print(f"DataSetu {__version__}")


@app.command()
def inspect(source: str = typer.Argument(..., help=SOURCE_HELP)):
    """Show what would be changed, and which districts need a decision."""
    try:
        sniffed, table, report = _read(source)
    except (OSError, ValueError) as err:
        _fail(err)
    console.print(f"[bold]{len(table):,} rows, {len(sniffed.columns)} columns[/bold]\n")
    for r in repairs(sniffed, report):
        console.print(f"• {r['what']}")
        for c in r.get("changes", []):
            console.print(f"    [red]{c['before']}[/red] → [green]{c['after']}[/green]")
        for c in r.get("unreadable", []):
            console.print(f"    [yellow]row {c['row']}: “{c['value']}” couldn’t be read, so it’s empty[/yellow]")
        if r.get("note"):
            console.print(f"    {r['note']}")
    d = report.district_stats
    if report.district_column:
        console.print(f"\n[bold]Districts:[/bold] {d.safe_matches} matched, {d.needs_review} to review, {d.rejected} rejected")
        shown = Table(box=None)
        for col in ("Row", "Name in file", "Why"):
            shown.add_column(col)
        rows = [(i + 1, r) for i, r in enumerate(table.to_pylist()) if r["lgd_verdict"] != "matched"]
        for i, r in rows[:25]:
            shown.add_row(str(i), str(r[report.district_column]), r["lgd_reason"])
        if rows:
            console.print(shown)


@app.command()
def clean(source: str = typer.Argument(..., help=SOURCE_HELP),
          out: Path = typer.Option(None, "--out", "-o", help="Where to write it. Ends in .csv or .parquet")):
    """Write a cleaned copy of a file."""
    try:
        _, table, report = _read(source)
        out = out or Path(f"{Path(source.split('?')[0]).stem}_clean.csv")
        out.write_bytes(DatasetStore.export_parquet(table) if out.suffix == ".parquet" else DatasetStore.export_csv(table))
    except (OSError, ValueError) as err:
        _fail(err)
    d = report.district_stats
    console.print(f"Wrote {len(table):,} rows to {out}. {d.needs_review + d.rejected} rows need a decision on their district.")


@app.command()
def bench(source: str = typer.Argument(..., help=SOURCE_HELP),
          queries: int = typer.Option(100, "--queries", "-n", min=1, help="How many queries to time")):
    """Time each step on this computer."""
    try:
        t0 = time.perf_counter()
        sniffed = sniff(source)
        t1 = time.perf_counter()
        table, _ = normalize(sniffed.table)
        t2 = time.perf_counter()
        store = DatasetStore()
        store.load(table)
        t3 = time.perf_counter()
        times = []
        for i in range(queries):
            s = time.perf_counter()
            store.query(page=1 + i % 3, limit=20)
            times.append((time.perf_counter() - s) * 1000)
    except (OSError, ValueError) as err:
        _fail(err)
    times.sort()
    out = Table(title=f"Measured now, on {len(table):,} rows")
    out.add_column("Step")
    out.add_column("Milliseconds", justify="right")
    for name, ms in (("Read the file", (t1 - t0) * 1000), ("Clean and match", (t2 - t1) * 1000),
                     ("Load", (t3 - t2) * 1000), ("One query, middle time", times[len(times) // 2]),
                     ("One query, slowest", times[-1])):
        out.add_row(name, f"{ms:.2f}")
    console.print(out)


@app.command()
def sdk(source: str = typer.Argument(..., help=SOURCE_HELP),
        out: Path = typer.Option(Path("datasetu_client.py"), "--out", "-o", help="Where to write it")):
    """Write a typed Python client for a file's API."""
    try:
        _, store, _ = _load(source)
        path = generate_sdk(build_app(store).openapi(), out)
    except (OSError, ValueError) as err:
        _fail(err)
    console.print(f"Wrote the client to {path}")


@app.command()
def serve(
    source: Optional[str] = typer.Argument(None, help=SOURCE_HELP + ". Leave it out to use the bundled survey."),
    host: str = typer.Option("127.0.0.1", "--host", "-h"),
    port: int = typer.Option(8000, "--port", "-p"),
    watch: bool = typer.Option(False, "--watch", "--cdc", help="Reload when the source changes"),
    interval: float = typer.Option(2.0, "--interval", help="Seconds between checks"),
):
    """Serve a file, or the bundled survey, as a website and API."""
    try:
        if source:
            _, store, _ = _load(source)
            api = build_app(store, {"source": Path(source).name})
        else:
            store, info = load_bundled()
            api = build_app(store, info)
    except (OSError, ValueError) as err:
        _fail(err)

    if source and watch:
        def reload(changed):
            _, table, report = _read(str(changed))
            console.print(f"{changed} changed. Now serving version {store.swap(table, report)}.")

        worker = CDCWorker(source=source, interval_s=interval, on_change=reload)

        @asynccontextmanager
        async def lifespan(_):
            worker.start()
            yield
            worker.stop()

        api.router.lifespan_context = lifespan

    console.print(f"Serving on http://{host}:{port}  (API reference at /docs). Press Ctrl+C to stop.")
    uvicorn.run(api, host=host, port=port, log_level="warning")


def main():
    app()


if __name__ == "__main__":
    main()
