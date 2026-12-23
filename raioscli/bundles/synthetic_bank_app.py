"""
Synthetic Bank API — RAIOS MVP Reference Application.

Connects to:
- PostgreSQL (DATABASE_URL) for accounts & transactions
- Redis (REDIS_URL, QUEUE_KEY) for transfer events
- MinIO S3 (S3_ENDPOINT, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY) for statements
- Floci Lambda (AWS_ENDPOINT_URL) for process-transfer function invocation
"""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field


DATABASE_URL = os.environ.get("DATABASE_URL", "")
REDIS_URL = os.environ.get("REDIS_URL", "")
QUEUE_KEY = os.environ.get("QUEUE_KEY", "raios:queue:transactions")
S3_ENDPOINT = os.environ.get("S3_ENDPOINT", "")
STATEMENTS_BUCKET = os.environ.get("STATEMENTS_BUCKET", "statements")
FLOCI_ENDPOINT = os.environ.get("FLOCI_ENDPOINT", "")
TRANSFER_FUNCTION = os.environ.get("TRANSFER_FUNCTION", "process-transfer")
RAIOS_REGION = os.environ.get("RAIOS_REGION", "ap-sg-1")
POD_NAME = os.environ.get("POD_NAME", platform.node() or "synthetic-bank")


class AccountCreate(BaseModel):
    owner: str = Field(min_length=1)
    initial_balance: float = Field(default=0.0, ge=0.0)


class DepositRequest(BaseModel):
    amount: float = Field(gt=0.0)


class TransferRequest(BaseModel):
    from_account_id: int = Field(ge=1)
    to_account_id: int = Field(ge=1)
    amount: float = Field(gt=0.0)


def _get_pg_conn():
    import psycopg2
    from psycopg2.extras import RealDictCursor

    return psycopg2.connect(DATABASE_URL, cursor_factory=RealDictCursor)


def _init_schema() -> None:
    if not DATABASE_URL:
        return
    conn = _get_pg_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS accounts (
                        id SERIAL PRIMARY KEY,
                        owner TEXT NOT NULL,
                        balance NUMERIC(14, 2) NOT NULL DEFAULT 0.00,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    );
                    CREATE TABLE IF NOT EXISTS transactions (
                        id SERIAL PRIMARY KEY,
                        from_account_id INTEGER REFERENCES accounts(id),
                        to_account_id INTEGER REFERENCES accounts(id),
                        kind TEXT NOT NULL,
                        amount NUMERIC(14, 2) NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    );
                    """
                )
    finally:
        conn.close()


def _publish_event(payload: dict[str, Any]) -> bool:
    if not REDIS_URL:
        return False
    try:
        import redis

        client = redis.from_url(REDIS_URL, decode_responses=True)
        client.rpush(QUEUE_KEY, json.dumps(payload))
        return True
    except Exception:
        return False


def _s3_client():
    import boto3

    return boto3.client(
        "s3",
        endpoint_url=S3_ENDPOINT,
        aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID", "raiosadmin"),
        aws_secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY", ""),
        region_name="us-east-1",
    )


def _invoke_transfer_function(payload: dict[str, Any]) -> dict[str, Any] | None:
    if not FLOCI_ENDPOINT:
        return None
    try:
        import boto3

        client = boto3.client(
            "lambda",
            endpoint_url=FLOCI_ENDPOINT,
            aws_access_key_id="test",
            aws_secret_access_key="test",
            region_name="us-east-1",
        )
        resp = client.invoke(
            FunctionName=TRANSFER_FUNCTION,
            Payload=json.dumps(payload).encode("utf-8"),
        )
        raw = resp["Payload"].read().decode("utf-8")
        return json.loads(raw) if raw else {"invoked": True}
    except Exception:
        return None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _init_schema()
    yield


app = FastAPI(
    title="RAIOS Bank API",
    version="0.4.1",
    lifespan=lifespan,
)


def _load_bank_ui_html() -> str:
    for candidate in (
        Path(__file__).resolve().parent / "index.html",
        Path(__file__).resolve().parent / "raios_bank_ui.html",
    ):
        if candidate.exists():
            return candidate.read_text(encoding="utf-8")
    return "<h1>RAIOS Bank</h1><p>Open <a href='/docs'>/docs</a> for API.</p>"


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def bank_ui() -> HTMLResponse:
    return HTMLResponse(content=_load_bank_ui_html())


@app.get("/meta")
def bank_meta() -> dict[str, str]:
    arch = platform.machine().lower()
    if arch in ("x86_64", "amd64"):
        arch = "amd64"
    elif arch in ("aarch64", "arm64"):
        arch = "arm64"
    return {
        "service": "raios-bank",
        "region": RAIOS_REGION,
        "arch": arch,
        "pod": POD_NAME,
    }


@app.get("/transactions")
def recent_transactions(limit: int = 25) -> list[dict[str, Any]]:
    conn = _get_pg_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT t.id, t.from_account_id, t.to_account_id, t.kind, t.amount, t.created_at,
                       fa.owner AS from_owner, ta.owner AS to_owner
                FROM transactions t
                LEFT JOIN accounts fa ON fa.id = t.from_account_id
                LEFT JOIN accounts ta ON ta.id = t.to_account_id
                ORDER BY t.id DESC
                LIMIT %s
                """,
                (max(1, min(limit, 100)),),
            )
            items = []
            for row in cur.fetchall():
                item = dict(row)
                item["amount"] = float(item["amount"])
                item["created_at"] = item["created_at"].isoformat()
                items.append(item)
            return items
    finally:
        conn.close()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "synthetic-bank"}


@app.get("/ready")
def ready() -> dict[str, Any]:
    db_ok = False
    if DATABASE_URL:
        try:
            conn = _get_pg_conn()
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
            conn.close()
            db_ok = True
        except Exception:
            db_ok = False
    if DATABASE_URL and not db_ok:
        raise HTTPException(status_code=503, detail="Database not ready")
    return {"status": "ready", "database": db_ok}


@app.post("/accounts", status_code=201)
def create_account(req: AccountCreate) -> dict[str, Any]:
    conn = _get_pg_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO accounts (owner, balance) VALUES (%s, %s) RETURNING id, owner, balance",
                    (req.owner, req.initial_balance),
                )
                row = dict(cur.fetchone())
                row["balance"] = float(row["balance"])
                return row
    finally:
        conn.close()


@app.get("/accounts")
def list_accounts() -> list[dict[str, Any]]:
    conn = _get_pg_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, owner, balance FROM accounts ORDER BY id")
            rows = [dict(r) for r in cur.fetchall()]
            for r in rows:
                r["balance"] = float(r["balance"])
            return rows
    finally:
        conn.close()


@app.get("/accounts/{account_id}")
def get_account(account_id: int) -> dict[str, Any]:
    conn = _get_pg_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, owner, balance FROM accounts WHERE id = %s", (account_id,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Account not found")
            result = dict(row)
            result["balance"] = float(result["balance"])
            return result
    finally:
        conn.close()


@app.post("/accounts/{account_id}/deposit")
def deposit(account_id: int, req: DepositRequest) -> dict[str, Any]:
    conn = _get_pg_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE accounts SET balance = balance + %s WHERE id = %s RETURNING id, owner, balance",
                    (req.amount, account_id),
                )
                row = cur.fetchone()
                if not row:
                    raise HTTPException(status_code=404, detail="Account not found")
                cur.execute(
                    "INSERT INTO transactions (to_account_id, kind, amount) VALUES (%s, 'deposit', %s)",
                    (account_id, req.amount),
                )
                result = dict(row)
                result["balance"] = float(result["balance"])
                return result
    finally:
        conn.close()


@app.post("/transfers")
def transfer(req: TransferRequest) -> dict[str, Any]:
    if req.from_account_id == req.to_account_id:
        raise HTTPException(status_code=400, detail="Source and destination accounts must differ")

    conn = _get_pg_conn()
    try:
        with conn:
            with conn.cursor() as cur:
                first_id, second_id = sorted([req.from_account_id, req.to_account_id])
                cur.execute(
                    "SELECT id, balance FROM accounts WHERE id IN (%s, %s) ORDER BY id FOR UPDATE",
                    (first_id, second_id),
                )
                rows = {r["id"]: float(r["balance"]) for r in cur.fetchall()}
                if req.from_account_id not in rows or req.to_account_id not in rows:
                    raise HTTPException(status_code=404, detail="Account not found")
                if rows[req.from_account_id] < req.amount:
                    raise HTTPException(status_code=409, detail="Insufficient funds")

                cur.execute(
                    "UPDATE accounts SET balance = balance - %s WHERE id = %s",
                    (req.amount, req.from_account_id),
                )
                cur.execute(
                    "UPDATE accounts SET balance = balance + %s WHERE id = %s",
                    (req.amount, req.to_account_id),
                )
                cur.execute(
                    "INSERT INTO transactions (from_account_id, to_account_id, kind, amount) "
                    "VALUES (%s, %s, 'transfer', %s) RETURNING id",
                    (req.from_account_id, req.to_account_id, req.amount),
                )
                tx_id = cur.fetchone()["id"]
    finally:
        conn.close()

    event = {
        "transaction_id": tx_id,
        "from_account_id": req.from_account_id,
        "to_account_id": req.to_account_id,
        "amount": req.amount,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    queued = _publish_event(event)
    fn_result = _invoke_transfer_function(event)
    return {
        **event,
        "queued": queued,
        "function_result": fn_result,
    }


@app.get("/accounts/{account_id}/transactions")
def account_transactions(account_id: int) -> list[dict[str, Any]]:
    conn = _get_pg_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, from_account_id, to_account_id, kind, amount, created_at "
                "FROM transactions WHERE from_account_id = %s OR to_account_id = %s "
                "ORDER BY id DESC",
                (account_id, account_id),
            )
            items = []
            for row in cur.fetchall():
                item = dict(row)
                item["amount"] = float(item["amount"])
                item["created_at"] = item["created_at"].isoformat()
                items.append(item)
            return items
    finally:
        conn.close()


@app.post("/accounts/{account_id}/statements", status_code=201)
def create_statement(account_id: int) -> dict[str, Any]:
    account = get_account(account_id)
    txs = account_transactions(account_id)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    key = f"account-{account_id}/statement-{ts}.json"
    body = json.dumps({"account": account, "transactions": txs, "generated_at": ts}, indent=2)

    if not S3_ENDPOINT:
        raise HTTPException(status_code=503, detail="Object storage endpoint not configured")

    s3 = _s3_client()
    s3.put_object(Bucket=STATEMENTS_BUCKET, Key=key, Body=body.encode("utf-8"))
    return {"bucket": STATEMENTS_BUCKET, "key": key}


@app.get("/accounts/{account_id}/statements")
def list_statements(account_id: int) -> dict[str, Any]:
    if not S3_ENDPOINT:
        raise HTTPException(status_code=503, detail="Object storage endpoint not configured")
    s3 = _s3_client()
    resp = s3.list_objects_v2(Bucket=STATEMENTS_BUCKET, Prefix=f"account-{account_id}/")
    keys = [obj["Key"] for obj in resp.get("Contents", [])]
    return {"bucket": STATEMENTS_BUCKET, "keys": keys}
