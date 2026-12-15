import base64
import io
import json
from pathlib import Path
import re
from typing import Optional
import zipfile
import typer

from raioscli.control.aws import FLOCI_PORT, FLOCI_RESOURCE_NAME
from raioscli.control.region import get_kube_namespaces
from raioscli.providers.kubernetes import exec_command


DEFAULT_RUNTIME = "python3.12"
DEFAULT_HANDLER = "index.handler"
DEFAULT_ROLE_ARN = "arn:aws:iam::000000000000:role/raios-lambda-role"
LOCAL_FLOCI_ENDPOINT = f"http://127.0.0.1:{FLOCI_PORT}"

_FN_NAME_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")


def validate_function_name(name: str) -> str:
    if not name or not _FN_NAME_PATTERN.match(name):
        print(
            "[RAIOS] Invalid function name. Use 1-64 alphanumeric characters, "
            "hyphens, or underscores, e.g. 'process-transfer'."
        )
        raise typer.Exit(code=1)
    return name


def parse_env_pairs(env_items: list[str]) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for item in env_items:
        if "=" not in item:
            print(f"[RAIOS] Invalid --env format '{item}'. Expected KEY=VALUE.")
            raise typer.Exit(code=1)
        key, value = item.split("=", 1)
        if not key:
            print(f"[RAIOS] Invalid --env key in '{item}'.")
            raise typer.Exit(code=1)
        parsed[key] = value
    return parsed


def default_function_source(name: str) -> str:
    if name == "process-transfer":
        return (
            "import json\n"
            "from datetime import datetime, timezone\n\n"
            "def handler(event, context):\n"
            "    amount = event.get('amount', 0) if isinstance(event, dict) else 0\n"
            "    return {\n"
            "        'statusCode': 200,\n"
            "        'function': 'process-transfer',\n"
            "        'processed': True,\n"
            "        'amount': amount,\n"
            "        'timestamp': datetime.now(timezone.utc).isoformat(),\n"
            "    }\n"
        )

    return (
        "def handler(event, context):\n"
        "    return {\n"
        "        'statusCode': 200,\n"
        f"        'function': {name!r},\n"
        "        'event': event,\n"
        "    }\n"
    )


def build_function_zip_bytes(
    name: str,
    *,
    code_path: Optional[str] = None,
) -> bytes:
    """
    Package a function into a zip archive in memory.
    Accepts an existing .zip, a single .py file, a directory, or generates a default handler.
    """
    if code_path:
        path = Path(code_path)
        if not path.exists():
            raise FileNotFoundError(f"Function code path not found: {code_path}")

        if path.is_file() and path.suffix.lower() == ".zip":
            return path.read_bytes()

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            if path.is_file():
                zf.write(path, arcname="index.py")
            else:
                for file_path in sorted(path.rglob("*")):
                    if file_path.is_file():
                        zf.write(file_path, arcname=file_path.relative_to(path).as_posix())
        return buf.getvalue()

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("index.py", default_function_source(name))
    return buf.getvalue()


def _run_aws(
    aws_args: list[str],
    *,
    system_namespace: str,
    context: str,
    input_text: Optional[str] = None,
):
    return exec_command(
        f"deployment/{FLOCI_RESOURCE_NAME}",
        ["aws", "--endpoint-url", LOCAL_FLOCI_ENDPOINT, *aws_args],
        namespace=system_namespace,
        context=context,
        container="awscli",
        input_text=input_text,
    )


def _print_result(result) -> bool:
    if result.stdout:
        print(result.stdout.strip())
    if result.returncode != 0:
        if result.stderr:
            print(result.stderr.strip())
        return False
    return True


def function_deploy(
    name: str,
    *,
    runtime: str = DEFAULT_RUNTIME,
    handler: str = DEFAULT_HANDLER,
    code_path: Optional[str] = None,
    env: Optional[list[str]] = None,
) -> None:
    validate_function_name(name)
    env_vars = parse_env_pairs(env or [])
    context, system_ns, _ = get_kube_namespaces()

    try:
        zip_bytes = build_function_zip_bytes(name, code_path=code_path)
    except FileNotFoundError as exc:
        print(f"[RAIOS] {exc}")
        raise typer.Exit(code=1)

    zip_b64 = base64.b64encode(zip_bytes).decode("ascii")
    exists = _run_aws(
        ["lambda", "get-function", "--function-name", name],
        system_namespace=system_ns,
        context=context,
    )

    if exists.returncode == 0:
        script = (
            'base64 -d > /tmp/raios-fn.zip && '
            'aws --endpoint-url "$1" lambda update-function-code '
            '--function-name "$2" --zip-file fileb:///tmp/raios-fn.zip'
        )
        res = exec_command(
            f"deployment/{FLOCI_RESOURCE_NAME}",
            ["sh", "-c", script, "raios-fn", LOCAL_FLOCI_ENDPOINT, name],
            namespace=system_ns,
            context=context,
            container="awscli",
            input_text=zip_b64,
        )
        if not _print_result(res):
            raise typer.Exit(code=1)

        if env_vars:
            env_json = json.dumps({"Variables": env_vars})
            cfg_res = _run_aws(
                [
                    "lambda",
                    "update-function-configuration",
                    "--function-name",
                    name,
                    "--environment",
                    env_json,
                ],
                system_namespace=system_ns,
                context=context,
            )
            if not _print_result(cfg_res):
                raise typer.Exit(code=1)

        print(f"[RAIOS] Function updated: {name} (via Floci)")
        return

    cmd_args = [
        "lambda",
        "create-function",
        "--function-name",
        name,
        "--runtime",
        runtime,
        "--handler",
        handler,
        "--role",
        DEFAULT_ROLE_ARN,
        "--zip-file",
        "fileb:///tmp/raios-fn.zip",
    ]
    if env_vars:
        cmd_args.extend(["--environment", json.dumps({"Variables": env_vars})])

    script = 'base64 -d > /tmp/raios-fn.zip && exec aws --endpoint-url "$1" "${@:2}"'
    res = exec_command(
        f"deployment/{FLOCI_RESOURCE_NAME}",
        ["sh", "-c", script, "raios-fn", LOCAL_FLOCI_ENDPOINT, *cmd_args],
        namespace=system_ns,
        context=context,
        container="awscli",
        input_text=zip_b64,
    )
    if not _print_result(res):
        raise typer.Exit(code=1)

    print(f"[RAIOS] Function deployed: {name} (runtime={runtime}, handler={handler})")


def function_list() -> None:
    context, system_ns, _ = get_kube_namespaces()
    res = _run_aws(
        ["lambda", "list-functions"],
        system_namespace=system_ns,
        context=context,
    )
    if not _print_result(res):
        raise typer.Exit(code=1)


def function_status(name: str) -> None:
    validate_function_name(name)
    context, system_ns, _ = get_kube_namespaces()
    res = _run_aws(
        ["lambda", "get-function", "--function-name", name],
        system_namespace=system_ns,
        context=context,
    )
    if not _print_result(res):
        raise typer.Exit(code=1)


def function_invoke(name: str, *, payload: str = "{}") -> None:
    validate_function_name(name)
    context, system_ns, _ = get_kube_namespaces()

    candidate = Path(payload)
    body = candidate.read_text(encoding="utf-8") if candidate.is_file() else payload

    script = (
        'cat > /tmp/raios-payload.json && '
        'aws --endpoint-url "$1" lambda invoke '
        '--function-name "$2" '
        '--cli-binary-format raw-in-base64-out '
        '--payload file:///tmp/raios-payload.json '
        '/tmp/raios-out.json >/dev/null && '
        'cat /tmp/raios-out.json'
    )
    res = exec_command(
        f"deployment/{FLOCI_RESOURCE_NAME}",
        ["sh", "-c", script, "raios-fn", LOCAL_FLOCI_ENDPOINT, name],
        namespace=system_ns,
        context=context,
        container="awscli",
        input_text=body,
    )
    if not _print_result(res):
        raise typer.Exit(code=1)


def function_logs(name: str, *, tail: int = 100) -> None:
    validate_function_name(name)
    context, system_ns, _ = get_kube_namespaces()

    res = _run_aws(
        ["logs", "tail", f"/aws/lambda/{name}"],
        system_namespace=system_ns,
        context=context,
    )
    if res.returncode == 0:
        if res.stdout:
            print(res.stdout.strip())
        return

    # Fallback: show recent Floci container logs if CloudWatch log group is not yet created
    fallback = exec_command(
        f"deployment/{FLOCI_RESOURCE_NAME}",
        ["sh", "-c", f"echo 'No CloudWatch log group /aws/lambda/{name} yet.'"],
        namespace=system_ns,
        context=context,
        container="awscli",
    )
    if fallback.stdout:
        print(fallback.stdout.strip())
    if res.stderr:
        print(res.stderr.strip())


def function_delete(name: str) -> None:
    validate_function_name(name)
    context, system_ns, _ = get_kube_namespaces()
    res = _run_aws(
        ["lambda", "delete-function", "--function-name", name],
        system_namespace=system_ns,
        context=context,
    )
    if not _print_result(res):
        raise typer.Exit(code=1)
    print(f"[RAIOS] Function deleted: {name}")
