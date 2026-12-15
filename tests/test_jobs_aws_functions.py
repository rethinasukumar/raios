import io
import subprocess
import zipfile
import yaml
from typer.testing import CliRunner

from raioscli.main import app
from raioscli.control import aws as aws_control
from raioscli.control import function as fn_control
from raioscli.control import job as job_control


runner = CliRunner()


def _ok(stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["kubectl"],
        returncode=0,
        stdout=stdout,
        stderr="",
    )


def _fail(stderr: str = "NotFound", code: int = 1) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["kubectl"],
        returncode=code,
        stdout="",
        stderr=stderr,
    )


# --------------------------------------------------
# Phase 3B: Jobs
# --------------------------------------------------


def test_job_create_schedule_run_and_delete(monkeypatch):
    applied: list[str] = []
    kubectl_calls: list[tuple] = []

    monkeypatch.setattr(
        job_control,
        "apply_manifest_yaml",
        lambda manifest, namespace, context: (applied.append(manifest) or _ok("applied")),
    )

    def fake_kubectl(*args, **kwargs):
        kubectl_calls.append(args)
        if args[:2] == ("get", "cronjob"):
            return _ok("cronjob exists")
        return _ok("ok")

    monkeypatch.setattr(job_control, "run_kubectl", fake_kubectl)

    create_res = runner.invoke(app, ["job", "create", "database-migration", "--cmd", "echo migrate"])
    assert create_res.exit_code == 0
    job_doc = yaml.safe_load(applied[0])
    assert job_doc["kind"] == "Job"
    assert job_doc["metadata"]["name"] == "raios-job-database-migration"

    sched_res = runner.invoke(app, ["job", "schedule", "nightly-report", "--cron", "0 1 * * *"])
    assert sched_res.exit_code == 0
    cron_doc = yaml.safe_load(applied[1])
    assert cron_doc["kind"] == "CronJob"
    assert cron_doc["spec"]["schedule"] == "0 1 * * *"

    bad_cron = runner.invoke(app, ["job", "schedule", "nightly-report", "--cron", "bad"])
    assert bad_cron.exit_code == 1

    run_res = runner.invoke(app, ["job", "run", "nightly-report"])
    assert run_res.exit_code == 0
    assert any("--from=cronjob/raios-cron-nightly-report" in c for c in kubectl_calls)

    del_res = runner.invoke(app, ["job", "delete", "nightly-report"])
    assert del_res.exit_code == 0


# --------------------------------------------------
# Phase 6: Floci AWS Compatibility
# --------------------------------------------------


def test_floci_manifests_and_aws_cli(monkeypatch):
    rendered = aws_control.build_floci_manifests(
        system_namespace="raios-system",
        workloads_namespace="raios-workloads",
        with_docker=True,
    )
    docs = list(yaml.safe_load_all(rendered))
    assert [d["kind"] for d in docs] == [
        "ServiceAccount",
        "Role",
        "RoleBinding",
        "PersistentVolumeClaim",
        "Secret",
        "Service",
        "Deployment",
    ]
    svc = docs[5]
    dep = docs[6]
    assert svc["spec"]["ports"][0]["port"] == 4566
    assert dep["spec"]["strategy"] == {"type": "Recreate"}
    containers = dep["spec"]["template"]["spec"]["containers"]
    assert [c["name"] for c in containers] == ["floci", "awscli"]
    env_map = {e["name"]: e["value"] for e in containers[0]["env"]}
    assert env_map["FLOCI_STORAGE_MODE"] == "hybrid"
    assert env_map["FLOCI_STORAGE_PERSISTENT_PATH"] == "/app/data"
    assert env_map["FLOCI_SERVICES_LAMBDA_EXECUTOR"] == "kubernetes"
    assert env_map["FLOCI_SERVICES_LAMBDA_KUBERNETES_NAMESPACE"] == "raios-workloads"
    mount_paths = [m["mountPath"] for m in containers[0]["volumeMounts"]]
    assert "/app/data" in mount_paths
    assert "/var/run/docker.sock" in mount_paths

    monkeypatch.setattr(aws_control, "ensure_namespace", lambda *a, **kw: _ok("ok"))
    monkeypatch.setattr(aws_control, "apply_manifest_yaml", lambda *a, **kw: _ok("applied"))
    monkeypatch.setattr(aws_control, "wait_for_rollout", lambda *a, **kw: _ok("rolled out"))
    monkeypatch.setattr(aws_control, "run_kubectl", lambda *a, **kw: _ok("raios-floci   1/1"))
    monkeypatch.setattr(
        aws_control,
        "get_service_endpoint",
        lambda *a, **kw: "raios-floci.raios-system.svc.cluster.local:4566",
    )

    en_res = runner.invoke(app, ["aws", "enable"])
    assert en_res.exit_code == 0
    assert "RAIOS AWS COMPATIBILITY ENABLED (Floci)" in en_res.stdout

    st_res = runner.invoke(app, ["aws", "status"])
    assert st_res.exit_code == 0
    assert "Floci Version" in st_res.stdout

    ep_res = runner.invoke(app, ["aws", "endpoint"])
    assert ep_res.exit_code == 0
    assert ":4566" in ep_res.stdout

    svc_res = runner.invoke(app, ["aws", "services"])
    assert svc_res.exit_code == 0
    assert "Lambda" in svc_res.stdout

    dis_res = runner.invoke(app, ["aws", "disable"])
    assert dis_res.exit_code == 0


# --------------------------------------------------
# Phase 3C: Functions via Floci
# --------------------------------------------------


def test_build_function_zip_default_and_custom_file(tmp_path):
    default_zip = fn_control.build_function_zip_bytes("process-transfer")
    with zipfile.ZipFile(io.BytesIO(default_zip)) as zf:
        assert "index.py" in zf.namelist()
        assert "process-transfer" in zf.read("index.py").decode("utf-8")

    custom_py = tmp_path / "my_fn.py"
    custom_py.write_text("def handler(e, c): return {'ok': True}\n", encoding="utf-8")
    custom_zip = fn_control.build_function_zip_bytes("my-fn", code_path=str(custom_py))
    with zipfile.ZipFile(io.BytesIO(custom_zip)) as zf:
        assert "index.py" in zf.namelist()
        assert "return {'ok': True}" in zf.read("index.py").decode("utf-8")


def test_function_deploy_invoke_list_delete(monkeypatch):
    exec_calls: list[tuple[list[str], str | None]] = []
    created = {"exists": False}

    def fake_exec(target, command, namespace, context, *, container=None, input_text=None):
        assert container == "awscli"
        exec_calls.append((command, input_text))
        if "get-function" in command:
            return _ok('{"Configuration": {"FunctionName": "process-transfer"}}') if created["exists"] else _fail("ResourceNotFoundException")
        if "create-function" in command:
            created["exists"] = True
            return _ok('{"FunctionName": "process-transfer"}')
        if "lambda invoke" in " ".join(command):
            return _ok('{"statusCode": 200, "processed": true}')
        if "list-functions" in command:
            return _ok('{"Functions": [{"FunctionName": "process-transfer"}]}')
        return _ok("ok")

    monkeypatch.setattr(fn_control, "exec_command", fake_exec)

    dep_res = runner.invoke(
        app,
        ["function", "deploy", "process-transfer", "--env", "BANK_ENV=local"],
    )
    assert dep_res.exit_code == 0
    assert "Function deployed: process-transfer" in dep_res.stdout

    # Second deploy updates existing function
    upd_res = runner.invoke(app, ["function", "deploy", "process-transfer"])
    assert upd_res.exit_code == 0
    assert "Function updated: process-transfer" in upd_res.stdout

    inv_res = runner.invoke(app, ["function", "invoke", "process-transfer", "--payload", '{"amount": 250}'])
    assert inv_res.exit_code == 0
    assert '"processed": true' in inv_res.stdout

    list_res = runner.invoke(app, ["function", "list"])
    assert list_res.exit_code == 0
    assert "process-transfer" in list_res.stdout

    del_res = runner.invoke(app, ["function", "delete", "process-transfer"])
    assert del_res.exit_code == 0
    assert "Function deleted: process-transfer" in del_res.stdout
