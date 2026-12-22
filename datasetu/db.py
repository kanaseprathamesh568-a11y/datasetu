"""An in-memory DuckDB store for one cleaned table.

The database can't open files, reach the network or load extensions, so SQL
written by a visitor can only read the table that was loaded.
"""

from __future__ import annotations

import io
import json
import re
import threading
import time
import warnings
from dataclasses import dataclass
from typing import Any, Optional

import duckdb
import pyarrow as pa
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

# DuckDB suggests a relation API here that takes no bound parameters in older versions.
warnings.filterwarnings("ignore", message="Arrow output on a DB-API result")

MAX_LIMIT = 50000
SQL_TIMEOUT_S = 5.0


def quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _is_number(kind: str) -> bool:
    return any(t in kind.lower() for t in ("int", "double", "float", "decimal"))


@dataclass
class QueryResult:
    rows: list[dict[str, Any]]
    total: int
    query_ms: float


class SQLNotAllowed(ValueError):
    """The statement isn't a single read-only query."""


class DatasetStore:
    """Holds the active table and answers queries on it."""

    table_name = "active_dataset"

    def __init__(self, dataset_name: str = "dataset"):
        self.dataset_name = dataset_name
        self.version = "1.0.0"
        self.report: Any = None
        self._columns: list[str] = []
        self._types: dict[str, str] = {}
        self._changelog: list[dict[str, Any]] = []
        self.conn = duckdb.connect(":memory:", config={
            "enable_external_access": "false",
            "autoinstall_known_extensions": "false",
            "autoload_known_extensions": "false",
            "memory_limit": "512MB",
            "threads": "2",
            "max_temp_directory_size": "0KB",
        })
        # Without this, SQL could read Python variables by name.
        self.conn.execute("SET python_enable_replacements = false")
        self.conn.execute("SET lock_configuration = true")

    # -- loading

    @property
    def columns(self) -> list[str]:
        return list(self._columns)

    get_columns = columns.fget

    def load(self, table: pa.Table, report: Any = None, version: str = "1.0.0") -> None:
        self.version = version
        self._replace(table, report, "First load")

    def swap(self, new_table: pa.Table, new_report: Any = None) -> str:
        """Replace the table in one transaction and raise the patch version."""
        major, minor, patch = (self.version.split(".") + ["0", "0"])[:3]
        self.version = f"{major}.{minor}.{int(patch) + 1}"
        self._replace(new_table, new_report or self.report, "Source file changed")
        return self.version

    def _replace(self, table: pa.Table, report: Any, reason: str) -> None:
        self.conn.register("_incoming", table)
        try:
            self.conn.execute("BEGIN")
            self.conn.execute(f"CREATE OR REPLACE TABLE {self.table_name} AS SELECT * FROM _incoming")
            self.conn.execute(f"CREATE OR REPLACE VIEW dataset AS SELECT * FROM {self.table_name}")
            self.conn.execute("COMMIT")
        except Exception:
            self.conn.execute("ROLLBACK")
            raise
        finally:
            self.conn.unregister("_incoming")
        self.report = report
        self._columns = [f.name for f in table.schema]
        self._types = {f.name: str(f.type) for f in table.schema}
        self._changelog.append({"version": self.version, "timestamp": time.time(), "rows": len(table),
                                "columns": len(self._columns), "reason": reason})

    def schema(self) -> list[dict[str, str]]:
        return [{"name": c, "type": self._types[c]} for c in self._columns]

    def changelog(self) -> list[dict[str, Any]]:
        return list(self._changelog)

    # -- querying

    def resolve_column(self, name: str) -> Optional[str]:
        """Find a column by name, ignoring case, spaces and underscores.

        "state" also finds "Administrative Hierarchy - State" when it's the only
        column with that word. If two columns fit, neither is picked.
        """
        def fold(s: str) -> str:
            return re.sub(r"[^a-z0-9%]+", " ", s.lower()).strip()

        if name in self._types:
            return name
        wanted = fold(name)
        if not wanted:
            return None
        same = [c for c in self._columns if fold(c) == wanted]
        if len(same) == 1:
            return same[0]
        words = set(wanted.split())
        partial = [c for c in self._columns if words <= set(fold(c).split()) and not c.startswith("lgd_")]
        return partial[0] if len(partial) == 1 else None

    def _column(self, name: str, what: str) -> str:
        found = self.resolve_column(name)
        if not found:
            raise ValueError(f"Unknown {what} “{name}”. Columns: {', '.join(self._columns)}")
        return found

    def _build(self, filters, sort, fields, q) -> tuple[str, str, str, list[Any]]:
        select = ", ".join(quote(self._column(f.strip(), "field")) for f in fields) if fields else "*"
        where, params = [], []
        for key, value in (filters or {}).items():
            if value is None:
                continue
            op, name = "=", key
            for suffix, symbol in (("__gte", ">="), ("__lte", "<=")):
                if key.endswith(suffix):
                    op, name = symbol, key[: -len(suffix)]
            col = self._column(name, "column filter")
            if isinstance(value, (list, tuple)):
                where.append(f"{quote(col)} IN ({', '.join('?' * len(value)) or 'NULL'})")
                params += list(value)
            elif _is_number(self._types[col]):
                try:
                    params.append(float(value))
                except ValueError:
                    raise ValueError(f"“{col}” holds numbers, so “{value}” can’t be compared with it.") from None
                where.append(f"{quote(col)} {op} ?")
            else:
                where.append(f"lower(CAST({quote(col)} AS VARCHAR)) {op} lower(?)")
                params.append(str(value))
        if q and q.strip():
            where.append("(" + " OR ".join(f"contains(lower(CAST({quote(c)} AS VARCHAR)), ?)" for c in self._columns) + ")")
            params += [q.strip()[:256].lower()] * len(self._columns)
        order = ""
        if sort and sort.strip():
            down = sort.strip().startswith("-")
            order = f"ORDER BY {quote(self._column(sort.strip().lstrip('-'), 'sort column'))} {'DESC' if down else 'ASC'} NULLS LAST"
        return select, f"WHERE {' AND '.join(where)}" if where else "", order, params

    def query_arrow(self, filters=None, sort=None, page=1, limit=50, fields=None, q=None) -> tuple[pa.Table, int, float]:
        started = time.perf_counter()
        page, limit = max(1, page), min(max(1, limit), MAX_LIMIT)
        select, where, order, params = self._build(filters, sort, fields, q)
        cur = self.conn.cursor()
        total = cur.execute(f"SELECT count(*) FROM {self.table_name} {where}", params).fetchone()[0]
        result = self.conn.cursor().execute(
            f"SELECT {select} FROM {self.table_name} {where} {order} LIMIT {limit} OFFSET {(page - 1) * limit}", params)
        table = result.to_arrow_table() if hasattr(result, "to_arrow_table") else result.fetch_arrow_table()
        return table, total, round((time.perf_counter() - started) * 1000, 2)

    def query(self, filters=None, sort=None, page=1, limit=50, fields=None, q=None) -> QueryResult:
        table, total, ms = self.query_arrow(filters, sort, page, limit, fields, q)
        return QueryResult(table.to_pylist(), total, ms)

    def execute_sql(self, sql: str, max_rows: int = 1000) -> dict[str, Any]:
        """Run one read-only query, with a time limit."""
        cur = self.conn.cursor()
        try:
            statements = cur.extract_statements(sql or "")
        except duckdb.Error as err:
            raise ValueError(str(err)) from None
        if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
            raise SQLNotAllowed("Only a single SELECT query can be run here.")
        timer = threading.Timer(SQL_TIMEOUT_S, cur.interrupt)
        started = time.perf_counter()
        timer.start()
        try:
            cur.execute(statements[0])
            cols = [d[0] for d in cur.description]
            rows = cur.fetchmany(max_rows + 1)
        except duckdb.InterruptException:
            raise ValueError(f"The query took longer than {SQL_TIMEOUT_S:.0f} seconds and was stopped.") from None
        except duckdb.Error as err:
            raise ValueError(str(err)) from None
        finally:
            timer.cancel()
        return {
            "columns": cols,
            "rows": [dict(zip(cols, r)) for r in rows[:max_rows]],
            "total_rows": min(len(rows), max_rows),
            "truncated": len(rows) > max_rows,
            "query_ms": round((time.perf_counter() - started) * 1000, 2),
            "executed_query": sql.strip(),
        }

    def summary(self, group_by: Optional[str] = None, metric: Optional[str] = None) -> dict[str, Any]:
        """Describe each column, and optionally total one column by another."""
        cur, t = self.conn.cursor(), self.table_name
        total = cur.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
        columns: dict[str, Any] = {}
        for col in self._columns:
            c, kind = quote(col), self._types[col]
            stat: dict[str, Any] = {"type": kind, "null_count": cur.execute(
                f"SELECT count(*) FROM {t} WHERE {c} IS NULL").fetchone()[0]}
            if _is_number(kind):
                low, high, mean, add = cur.execute(f"SELECT min({c}), max({c}), avg({c}), sum({c}) FROM {t}").fetchone()
                stat |= {"min": low, "max": high, "mean": None if mean is None else round(mean, 2),
                         "sum": None if add is None else round(add, 2)}
            else:
                stat["distinct_count"] = cur.execute(f"SELECT count(DISTINCT {c}) FROM {t}").fetchone()[0]
                stat["top_values"] = [{"value": v, "count": n} for v, n in cur.execute(
                    f"SELECT {c}, count(*) n FROM {t} WHERE {c} IS NOT NULL GROUP BY 1 ORDER BY n DESC, 1 LIMIT 5").fetchall()]
            columns[col] = stat

        grouped = None
        if group_by:
            g, expr = quote(self._column(group_by, "group_by column")), "count(*)"
            if metric:
                func, _, name = metric.partition(":")
                if func.lower() not in ("sum", "avg", "min", "max", "count") or not name:
                    raise ValueError("Write the metric as function:column, for example avg:stunted_pct.")
                expr = f"{func.lower()}({quote(self._column(name, 'metric column'))})"
            grouped = [{"group": a, "metric": b} for a, b in cur.execute(
                f"SELECT {g}, {expr} v FROM {t} GROUP BY 1 ORDER BY v DESC NULLS LAST LIMIT 100").fetchall()]
        return {"total_rows": total, "columns": columns, "grouped": grouped}

    # -- exports

    @staticmethod
    def export_csv(table: pa.Table) -> bytes:
        buf = io.BytesIO()
        pacsv.write_csv(table, buf)
        return buf.getvalue()

    @staticmethod
    def export_parquet(table: pa.Table) -> bytes:
        buf = io.BytesIO()
        pq.write_table(table, buf, compression="snappy")
        return buf.getvalue()

    @staticmethod
    def export_ndjson(rows: list[dict[str, Any]]) -> str:
        return "\n".join(json.dumps(r, default=str, ensure_ascii=False) for r in rows)
