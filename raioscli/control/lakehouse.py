"""
RAIOS Lakehouse — In-Process DuckDB SQL Analytics over Silo S3 (0 MiB K8s RAM).

Maps to AWS Athena / GCP BigQuery / Azure Synapse without Spark or Trino JVMs:
- Runs DuckDB in-process inside the CLI / Control Plane (0 extra pods, 0 MiB K8s RAM)
- Resolves `s3://<bucket>/<glob>` paths directly from RAIOS Silo (MinIO) S3
- Queries JSON, NDJSON, CSV, and Parquet files natively offline
"""

import base64
import fnmatch
import json
from pathlib import Path
import re
import tempfile
import time
from typing import Any

import typer

from raioscli.control.region import get_kube_target
from raioscli.control.storage import _run_mc


_S3_URI_RE = re.compile(r"s3://([a-z0-9][a-z0-9\-]*)/([^'\"\s)]+)")
_QUERYABLE_EXTS = (".json", ".jsonl", ".ndjson", ".csv", ".tsv", ".parquet")

LAKEHOUSE_PRESETS: list[dict[str, str]] = [
    {
        "id": "plant-dna",
        "title": "Plant DNA Reports (S3 JSON)",
        "sql": (
            "SELECT label_a, label_b, similarity_pct, matching_positions, different_positions, sha256 "
            "FROM read_json_auto('s3://statements/plant-dna/*.json') "
            "ORDER BY similarity_pct DESC"
        ),
    },
    {
        "id": "bank-statements",
        "title": "RAIOS Bank Statements (S3 JSON)",
        "sql": (
            "SELECT account.owner AS owner, account.balance AS balance, generated_at "
            "FROM read_json_auto('s3://statements/account-*/*.json') "
            "ORDER BY generated_at DESC"
        ),
    },
    {
        "id": "engine-check",
        "title": "DuckDB Lakehouse Engine Check",
        "sql": "SELECT version() AS duckdb_version, current_timestamp AS queried_at, '0 MiB K8s RAM' AS footprint",
    },
]


def _import_duckdb():
    try:
        import duckdb  # type: ignore

        return duckdb
    except ImportError as exc:
        raise RuntimeError(
            "DuckDB is not installed. Run: pip install duckdb"
        ) from exc


def _list_s3_objects(bucket: str, *, namespace: str, context: str) -> list[dict[str, Any]]:
    res = _run_mc(
        ["ls", "--recursive", "--json", f"local/{bucket}"],
        namespace=namespace,
        context=context,
    )
    if res.returncode != 0 or not (res.stdout or "").strip():
        return []
    out: list[dict[str, Any]] = []
    for line in res.stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if obj.get("type") == "file" and obj.get("key"):
            out.append(
                {
                    "bucket": bucket,
                    "key": str(obj["key"]).lstrip("/"),
                    "size": int(obj.get("size") or 0),
                }
            )
    return out


def _list_s3_buckets(*, namespace: str, context: str) -> list[str]:
    res = _run_mc(["ls", "--json", "local"], namespace=namespace, context=context)
    if res.returncode != 0 or not (res.stdout or "").strip():
        return []
    buckets: list[str] = []
    for line in res.stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        key = str(obj.get("key") or "").strip("/")
        if key:
            buckets.append(key)
    return sorted(set(buckets))


def _fetch_s3_object_bytes(bucket: str, key: str, *, namespace: str, context: str) -> bytes:
    """
    Fetch an object from Silo S3 via base64 so binary formats (Parquet) and
    UTF-8 text (JSON/CSV) transfer cleanly across Windows/macOS/Linux.
    """
    from raioscli.control.storage import STORE_RESOURCE_NAME, STORE_SECRET_NAME
    from raioscli.providers.kubernetes import exec_command, get_secret_data

    sec = get_secret_data(STORE_SECRET_NAME, namespace=namespace, context=context) or {}
    user = sec.get("MINIO_ROOT_USER") or "raiosadmin"
    pwd = sec.get("MINIO_ROOT_PASSWORD") or ""
    safe_target = f"local/{bucket}/{key}"
    script = (
        f"mc alias set local http://127.0.0.1:9000 '{user}' '{pwd}' >/dev/null 2>&1 && "
        f"mc cat '{safe_target}' | base64 | tr -d '\\n'"
    )
    res = exec_command(
        f"statefulset/{STORE_RESOURCE_NAME}",
        ["sh", "-c", script],
        namespace=namespace,
        context=context,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Failed to read s3://{bucket}/{key}: {(res.stderr or res.stdout).strip()}")
    return base64.b64decode((res.stdout or "").strip().encode("ascii"))


def lakehouse_status_data() -> dict[str, Any]:
    try:
        duckdb = _import_duckdb()
        dd_ver = str(duckdb.__version__)
        engine = f"duckdb {dd_ver}"
        available = True
    except Exception:
        dd_ver = ""
        engine = "duckdb (not installed)"
        available = False

    context, namespace = get_kube_target()
    buckets = _list_s3_buckets(namespace=namespace, context=context)
    datasets: list[dict[str, Any]] = []
    for b in buckets:
        for obj in _list_s3_objects(b, namespace=namespace, context=context):
            low = obj["key"].lower()
            if low.endswith(_QUERYABLE_EXTS):
                ext = low.rsplit(".", 1)[-1]
                fmt = "parquet" if ext == "parquet" else ("csv" if ext == "csv" else "json")
                datasets.append(
                    {
                        "bucket": b,
                        "key": obj["key"],
                        "uri": f"s3://{b}/{obj['key']}",
                        "size": obj["size"],
                        "format": fmt,
                    }
                )
    return {
        "available": available,
        "duckdb_installed": available,
        "duckdb_version": dd_ver,
        "engine": engine,
        "footprint": "0 MiB K8s RAM (in-process)",
        "buckets": buckets,
        "datasets": datasets[:100],
        "objects": datasets[:100],
        "presets": LAKEHOUSE_PRESETS,
    }


def _json_safe(val: Any) -> Any:
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    if isinstance(val, (list, tuple)):
        return [_json_safe(v) for v in val]
    if isinstance(val, dict):
        return {str(k): _json_safe(v) for k, v in val.items()}
    return str(val)


def lakehouse_query_data(sql: str, *, limit: int = 200) -> dict[str, Any]:
    clean_sql = (sql or "").strip()
    if not clean_sql:
        raise ValueError("SQL query cannot be empty.")

    duckdb = _import_duckdb()
    t0 = time.perf_counter()
    matches = list(_S3_URI_RE.finditer(clean_sql))
    sources_loaded: list[str] = []

    with tempfile.TemporaryDirectory(prefix="raios-lakehouse-") as tmpdir:
        tmp_root = Path(tmpdir)
        rewritten_sql = clean_sql

        if matches:
            context, namespace = get_kube_target()
            bucket_cache: dict[str, list[dict[str, Any]]] = {}
            replacements: dict[str, str] = {}

            for m in matches:
                full_uri = m.group(0)
                if full_uri in replacements:
                    continue
                bucket = m.group(1)
                pattern = m.group(2)
                if bucket not in bucket_cache:
                    bucket_cache[bucket] = _list_s3_objects(bucket, namespace=namespace, context=context)
                matched_keys = [
                    o["key"] for o in bucket_cache[bucket] if fnmatch.fnmatch(o["key"], pattern)
                ]
                if not matched_keys:
                    raise RuntimeError(
                        f"No S3 objects matched '{full_uri}'. "
                        "Archive a report from Plant DNA Detective or RAIOS Bank first, or upload a file with 'raios storage put'."
                    )
                for key in matched_keys:
                    dest = tmp_root / bucket / key
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(
                        _fetch_s3_object_bytes(bucket, key, namespace=namespace, context=context)
                    )
                    sources_loaded.append(f"s3://{bucket}/{key}")

                local_pattern = (tmp_root / bucket / pattern).as_posix()
                replacements[full_uri] = local_pattern

            for uri, local_pat in replacements.items():
                rewritten_sql = rewritten_sql.replace(uri, local_pat)

        con = duckdb.connect(":memory:")
        try:
            cur = con.execute(rewritten_sql)
            cols = [d[0] for d in (cur.description or [])]
            raw_rows = cur.fetchmany(max(1, min(limit, 1000)))
            rows = [[_json_safe(cell) for cell in row] for row in raw_rows]
        finally:
            con.close()

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    return {
        "engine": f"duckdb {duckdb.__version__}",
        "sql": clean_sql,
        "columns": cols,
        "rows": rows,
        "row_count": len(rows),
        "elapsed_ms": elapsed_ms,
        "sources": sources_loaded,
        "fetched_s3_files": len(sources_loaded),
    }


def lakehouse_status() -> None:
    data = lakehouse_status_data()
    print("\nRAIOS LAKEHOUSE STATUS (DuckDB over Silo S3)")
    print("------------------------------------------------------------------")
    print(f"Engine     : {data['engine']}")
    print(f"Footprint  : {data['footprint']}")
    print(f"Buckets    : {', '.join(data['buckets']) or 'none'}")
    print(f"Datasets   : {len(data['datasets'])} queryable JSON/CSV/Parquet object(s)\n")


def lakehouse_tables() -> None:
    data = lakehouse_status_data()
    print("\nRAIOS LAKEHOUSE — QUERYABLE S3 DATASETS (JSON / CSV / PARQUET)")
    print("--------------------------------------------------------------------------")
    if not data["datasets"]:
        print("No queryable objects found in Silo S3 yet.")
        print("Tip: Archive a report in Plant DNA Detective or RAIOS Bank, or run:")
        print("     raios storage put statements demo.csv data.csv\n")
        return
    print(f"{'S3 URI':<58}{'Bytes'}")
    print("--------------------------------------------------------------------------")
    for d in data["datasets"]:
        print(f"{d['uri']:<58}{d['size']}")
    print("")


def lakehouse_query(sql: str, *, limit: int = 50) -> None:
    try:
        res = lakehouse_query_data(sql, limit=limit)
    except Exception as exc:
        print(f"[RAIOS] Lakehouse query failed: {exc}")
        raise typer.Exit(code=1)

    print(f"\nRAIOS LAKEHOUSE QUERY ({res['engine']} • {res['row_count']} row(s) • {res['elapsed_ms']}ms)")
    print("--------------------------------------------------------------------------")
    if not res["columns"]:
        print("Query executed successfully (0 columns returned).\n")
        return
    widths = [
        min(32, max(len(str(col)), *(len(str(r[i])) for r in res["rows"]))) if res["rows"] else len(str(col))
        for i, col in enumerate(res["columns"])
    ]
    header = "  ".join(str(c)[:w].ljust(w) for c, w in zip(res["columns"], widths))
    print(header)
    print("-" * len(header))
    for row in res["rows"]:
        print("  ".join(str(v)[:w].ljust(w) for v, w in zip(row, widths)))
    print("")
