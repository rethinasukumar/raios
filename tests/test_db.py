import subprocess
import yaml
from typer.testing import CliRunner

from raioscli.main import app
from raioscli.control import db as db_control


runner = CliRunner()


def _ok(stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["kubectl"],
        returncode=0,
        stdout=stdout,
        stderr="",
    )


def test_build_postgres_manifests_structure():
    rendered = db_control.build_postgres_manifests(
        "bank",
        namespace="raios-workloads",
        password="secret-password",
        storage_size="2Gi",
        include_secret=True,
    )
    docs = list(yaml.safe_load_all(rendered))
    kinds = [d["kind"] for d in docs]
    assert kinds == ["Secret", "Service", "StatefulSet"]

    secret, service, sts = docs
    assert secret["metadata"]["name"] == "raios-db-bank-credentials"
    assert secret["stringData"]["POSTGRES_DB"] == "bank"
    assert "raios-db-bank.raios-workloads.svc.cluster.local:5432/bank" in secret["stringData"]["DATABASE_URL"]

    assert service["metadata"]["name"] == "raios-db-bank"
    assert service["spec"]["type"] == "ClusterIP"
    assert service["spec"]["ports"][0]["port"] == 5432

    assert sts["metadata"]["name"] == "raios-db-bank"
    container = sts["spec"]["template"]["spec"]["containers"][0]
    assert container["image"] == db_control.POSTGRES_IMAGE
    assert "readinessProbe" in container
    assert "livenessProbe" in container
    assert sts["spec"]["volumeClaimTemplates"][0]["spec"]["resources"]["requests"]["storage"] == "2Gi"


def test_db_create_and_idempotent_secret_reuse(monkeypatch):
    applied_yamls: list[str] = []

    monkeypatch.setattr(db_control, "get_secret_data", lambda *a, **kw: None)
    monkeypatch.setattr(db_control, "_sync_db_secret_to_floci", lambda *a, **kw: True)
    monkeypatch.setattr(
        db_control,
        "apply_manifest_yaml",
        lambda manifest, namespace, context: (applied_yamls.append(manifest) or _ok("configured")),
    )
    monkeypatch.setattr(
        db_control,
        "wait_for_statefulset_rollout",
        lambda name, namespace, context, timeout="180s": _ok("statefulset rolled out"),
    )
    monkeypatch.setattr(
        db_control,
        "get_service_endpoint",
        lambda name, namespace, context: f"{name}.{namespace}.svc.cluster.local:5432",
    )

    res1 = runner.invoke(app, ["db", "create", "bank", "--size", "2Gi"])
    assert res1.exit_code == 0
    assert "Database ready: bank" in res1.stdout
    docs1 = list(yaml.safe_load_all(applied_yamls[0]))
    assert [d["kind"] for d in docs1] == ["Secret", "Service", "StatefulSet"]

    # Second create with existing secret should NOT overwrite Secret
    monkeypatch.setattr(
        db_control,
        "get_secret_data",
        lambda *a, **kw: {"POSTGRES_PASSWORD": "existing-password"},
    )
    res2 = runner.invoke(app, ["db", "create", "bank"])
    assert res2.exit_code == 0
    assert "Reusing existing credentials secret" in res2.stdout
    docs2 = list(yaml.safe_load_all(applied_yamls[1]))
    assert [d["kind"] for d in docs2] == ["Service", "StatefulSet"]


def test_db_credentials_and_connect(monkeypatch):
    exec_calls: list[tuple] = []

    monkeypatch.setattr(
        db_control,
        "get_secret_data",
        lambda *a, **kw: {
            "POSTGRES_HOST": "raios-db-bank.raios-workloads.svc.cluster.local",
            "POSTGRES_PORT": "5432",
            "POSTGRES_DB": "bank",
            "POSTGRES_USER": "raios",
            "POSTGRES_PASSWORD": "pw",
            "DATABASE_URL": "postgresql://raios:pw@raios-db-bank.raios-workloads.svc.cluster.local:5432/bank",
        },
    )
    monkeypatch.setattr(
        db_control,
        "exec_interactive",
        lambda target, command, namespace, context: (exec_calls.append((target, command)) or 0),
    )

    cred_res = runner.invoke(app, ["db", "credentials", "bank"])
    assert cred_res.exit_code == 0
    assert "DATABASE_URL" in cred_res.stdout
    assert "raios-db-bank.raios-workloads.svc.cluster.local" in cred_res.stdout

    conn_res = runner.invoke(app, ["db", "connect", "bank"])
    assert conn_res.exit_code == 0
    assert exec_calls == [("statefulset/raios-db-bank", ["psql", "-U", "raios", "-d", "bank"])]


def test_db_delete_preserves_pvc_by_default(monkeypatch):
    kubectl_calls: list[tuple] = []

    def fake_kubectl(*args, **kwargs):
        kubectl_calls.append(args)
        return _ok("deleted")

    monkeypatch.setattr(db_control, "run_kubectl", fake_kubectl)

    safe_res = runner.invoke(app, ["db", "delete", "bank"])
    assert safe_res.exit_code == 0
    assert "PVC and credentials preserved" in safe_res.stdout
    assert not any("pvc" in c for c in kubectl_calls)
    assert not any("secret" in c for c in kubectl_calls)

    kubectl_calls.clear()
    wipe_res = runner.invoke(app, ["db", "delete", "bank", "--delete-data"])
    assert wipe_res.exit_code == 0
    assert "deleted with persistent data" in wipe_res.stdout
    assert any("pvc" in c for c in kubectl_calls)
    assert any("secret" in c for c in kubectl_calls)


def test_db_logs_restart_and_invalid_name(monkeypatch):
    monkeypatch.setattr(
        db_control,
        "statefulset_logs",
        lambda name, namespace, context, tail=100: _ok("database system is ready to accept connections"),
    )
    monkeypatch.setattr(
        db_control,
        "restart_statefulset",
        lambda name, namespace, context: _ok("restarted"),
    )
    monkeypatch.setattr(
        db_control,
        "wait_for_statefulset_rollout",
        lambda name, namespace, context, timeout="180s": _ok("rolled out"),
    )

    logs_res = runner.invoke(app, ["db", "logs", "bank", "--tail", "25"])
    assert logs_res.exit_code == 0
    assert "ready to accept connections" in logs_res.stdout

    restart_res = runner.invoke(app, ["db", "restart", "bank"])
    assert restart_res.exit_code == 0
    assert "Database restarted: bank" in restart_res.stdout

    bad_res = runner.invoke(app, ["db", "create", "Invalid_Name"])
    assert bad_res.exit_code == 1
    assert "Invalid database name" in bad_res.stdout
