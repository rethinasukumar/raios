"""
RAIOS AWS Protocol Gateway.

Listens on port 4566 (AWS-compatible endpoint):
- Intercepts AWS RDS Query API calls (CreateDBInstance, DescribeDBInstances,
  DeleteDBInstance) and executes them through RAIOS's pluggable RuntimeProvider
  (real persistent Kubernetes PostgreSQL StatefulSet + PVC).
- Transparently proxies all other AWS API calls (Lambda, DynamoDB, SQS, S3,
  Secrets Manager, STS, CloudWatch Logs) to Floci upstream.
"""

import os
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs
import urllib.request
from uuid import uuid4
from xml.sax.saxutils import escape

from fastapi import FastAPI, Request, Response
import typer

from raioscli.runtime import DatabaseRecord, get_runtime


RDS_XMLNS = "http://rds.amazonaws.com/doc/2014-10-31/"
DEFAULT_FLOCI_UPSTREAM = "http://127.0.0.1:4567"

_HOP_BY_HOP_HEADERS = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "host",
    "content-length",
}


def floci_upstream_url() -> str:
    return os.environ.get("RAIOS_FLOCI_URL", DEFAULT_FLOCI_UPSTREAM).rstrip("/")


def _render_db_instance_xml(db: DatabaseRecord, db_class: str = "db.t3.micro") -> str:
    return (
        "<DBInstance>"
        f"<DBInstanceIdentifier>{escape(db.name)}</DBInstanceIdentifier>"
        f"<DBInstanceClass>{escape(db_class)}</DBInstanceClass>"
        f"<Engine>{escape(db.engine)}</Engine>"
        f"<DBInstanceStatus>{escape(db.status)}</DBInstanceStatus>"
        f"<MasterUsername>{escape(db.username)}</MasterUsername>"
        "<Endpoint>"
        f"<Address>{escape(db.host)}</Address>"
        f"<Port>{db.port}</Port>"
        "</Endpoint>"
        f"<AllocatedStorage>{db.storage_gb}</AllocatedStorage>"
        "</DBInstance>"
    )


def _rds_error_xml(code: str, message: str, status_code: int = 400) -> Response:
    req_id = str(uuid4())
    xml = (
        f'<ErrorResponse xmlns="{RDS_XMLNS}">'
        "<Error>"
        "<Type>Sender</Type>"
        f"<Code>{escape(code)}</Code>"
        f"<Message>{escape(message)}</Message>"
        "</Error>"
        f"<RequestId>{req_id}</RequestId>"
        "</ErrorResponse>"
    )
    return Response(content=xml, status_code=status_code, media_type="text/xml")


def _extract_query_params(request: Request, body: bytes) -> dict[str, str]:
    params: dict[str, str] = dict(request.query_params)
    content_type = request.headers.get("content-type", "").lower()
    if body and (
        "application/x-www-form-urlencoded" in content_type
        or b"Action=" in body
    ):
        parsed = parse_qs(body.decode("utf-8", errors="ignore"), keep_blank_values=True)
        for key, values in parsed.items():
            if values:
                params[key] = values[0]
    return params


def handle_rds_action(action: str, params: dict[str, str]) -> Response:
    runtime = get_runtime()
    req_id = str(uuid4())

    if action == "CreateDBInstance":
        db_id = (params.get("DBInstanceIdentifier") or "").strip().lower()
        if not db_id:
            return _rds_error_xml("InvalidParameterValue", "DBInstanceIdentifier is required", 400)

        engine = (params.get("Engine") or "postgres").lower()
        if not engine.startswith("postgres"):
            return _rds_error_xml(
                "InvalidParameterValue",
                f"RAIOS RDS gateway currently supports 'postgres' engine (got '{engine}')",
                400,
            )

        db_class = params.get("DBInstanceClass") or "db.t3.micro"
        alloc = params.get("AllocatedStorage") or "1"
        try:
            storage_gb = max(1, min(int(alloc), 20))
        except ValueError:
            storage_gb = 1

        try:
            record = runtime.create_database(db_id, size=f"{storage_gb}Gi", wait=False)
        except (SystemExit, typer.Exit) as exc:
            return _rds_error_xml(
                "InvalidDBInstanceState",
                f"Failed to create RAIOS database '{db_id}' (exit {getattr(exc, 'exit_code', 1)})",
                400,
            )

        xml = (
            f'<CreateDBInstanceResponse xmlns="{RDS_XMLNS}">'
            "<CreateDBInstanceResult>"
            f"{_render_db_instance_xml(record, db_class=db_class)}"
            "</CreateDBInstanceResult>"
            f"<ResponseMetadata><RequestId>{req_id}</RequestId></ResponseMetadata>"
            "</CreateDBInstanceResponse>"
        )
        return Response(content=xml, status_code=200, media_type="text/xml")

    if action == "DescribeDBInstances":
        target_id = (params.get("DBInstanceIdentifier") or "").strip().lower()
        records = runtime.list_databases()
        if target_id:
            records = [r for r in records if r.name == target_id]
            if not records:
                return _rds_error_xml(
                    "DBInstanceNotFound",
                    f"DBInstance {target_id} not found.",
                    404,
                )

        items_xml = "".join(_render_db_instance_xml(r) for r in records)
        xml = (
            f'<DescribeDBInstancesResponse xmlns="{RDS_XMLNS}">'
            "<DescribeDBInstancesResult>"
            f"<DBInstances>{items_xml}</DBInstances>"
            "</DescribeDBInstancesResult>"
            f"<ResponseMetadata><RequestId>{req_id}</RequestId></ResponseMetadata>"
            "</DescribeDBInstancesResponse>"
        )
        return Response(content=xml, status_code=200, media_type="text/xml")

    if action == "DeleteDBInstance":
        db_id = (params.get("DBInstanceIdentifier") or "").strip().lower()
        if not db_id:
            return _rds_error_xml("InvalidParameterValue", "DBInstanceIdentifier is required", 400)

        existing = [r for r in runtime.list_databases() if r.name == db_id]
        if not existing:
            return _rds_error_xml(
                "DBInstanceNotFound",
                f"DBInstance {db_id} not found.",
                404,
            )

        delete_data = (params.get("DeleteAutomatedBackups") or "").lower() == "true"
        try:
            runtime.delete_database(db_id, delete_data=delete_data)
        except (SystemExit, typer.Exit):
            return _rds_error_xml("InvalidDBInstanceState", f"Failed to delete '{db_id}'", 500)

        deleted_record = DatabaseRecord(
            name=existing[0].name,
            engine=existing[0].engine,
            status="deleting",
            host=existing[0].host,
            port=existing[0].port,
            username=existing[0].username,
            storage_gb=existing[0].storage_gb,
        )
        xml = (
            f'<DeleteDBInstanceResponse xmlns="{RDS_XMLNS}">'
            "<DeleteDBInstanceResult>"
            f"{_render_db_instance_xml(deleted_record)}"
            "</DeleteDBInstanceResult>"
            f"<ResponseMetadata><RequestId>{req_id}</RequestId></ResponseMetadata>"
            "</DeleteDBInstanceResponse>"
        )
        return Response(content=xml, status_code=200, media_type="text/xml")

    return _rds_error_xml("InvalidAction", f"Unsupported RDS action: {action}", 400)


def _open_upstream(req: urllib.request.Request, timeout: int = 30):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return opener.open(req, timeout=timeout)


def proxy_to_floci(
    *,
    method: str,
    path: str,
    query: str,
    headers: dict[str, str],
    body: bytes,
) -> Response:
    upstream = floci_upstream_url()
    target_url = f"{upstream}/{path.lstrip('/')}"
    if query:
        target_url = f"{target_url}?{query}"

    fwd_headers = {
        k: v for k, v in headers.items() if k.lower() not in _HOP_BY_HOP_HEADERS
    }
    req = urllib.request.Request(
        target_url,
        data=body if method.upper() not in ("GET", "HEAD") else None,
        headers=fwd_headers,
        method=method.upper(),
    )
    try:
        with _open_upstream(req, timeout=30) as resp:
            resp_body = resp.read()
            resp_headers = {
                k: v for k, v in resp.getheaders() if k.lower() not in _HOP_BY_HOP_HEADERS
            }
            return Response(
                content=resp_body,
                status_code=resp.status,
                headers=resp_headers,
            )
    except HTTPError as err:
        err_body = err.read()
        err_headers = {
            k: v for k, v in err.headers.items() if k.lower() not in _HOP_BY_HOP_HEADERS
        }
        return Response(
            content=err_body,
            status_code=err.code,
            headers=err_headers,
        )
    except URLError as err:
        return Response(
            content=(
                f"Floci upstream unreachable at {upstream}: {err.reason}. "
                "Start port-forward: kubectl -n raios-system port-forward svc/raios-floci 4567:4566"
            ),
            status_code=502,
            media_type="text/plain",
        )


gateway_app = FastAPI(
    title="RAIOS AWS Protocol Gateway",
    version="0.2.0",
)

INTERCEPTED_RDS_ACTIONS = {
    "CreateDBInstance",
    "DescribeDBInstances",
    "DeleteDBInstance",
}


@gateway_app.get("/_raios/gateway")
def gateway_health() -> dict:
    runtime = get_runtime()
    return {
        "status": "ok",
        "gateway": "raios-aws-gateway",
        "runtime": runtime.info(),
        "intercepted_services": {"rds": sorted(INTERCEPTED_RDS_ACTIONS)},
        "floci_upstream": floci_upstream_url(),
    }


@gateway_app.api_route(
    "/{full_path:path}",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"],
)
async def dispatch_aws(full_path: str, request: Request) -> Response:
    body = await request.body()
    params = _extract_query_params(request, body)
    action = params.get("Action")

    if action in INTERCEPTED_RDS_ACTIONS:
        return handle_rds_action(action, params)

    return proxy_to_floci(
        method=request.method,
        path=full_path,
        query=request.url.query,
        headers=dict(request.headers),
        body=body,
    )
