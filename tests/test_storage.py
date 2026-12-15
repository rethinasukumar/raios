import subprocess
import yaml
from typer.testing import CliRunner

from raioscli.main import app
from raioscli.control import storage as storage_control
from raioscli.control import volume as volume_control


runner = CliRunner()


def _ok(stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["kubectl"],
        returncode=0,
        stdout=stdout,
        stderr="",
    )


def test_volume_manifest_and_lifecycle(monkeypatch):
    applied: list[str] = []
    kubectl_calls: list[tuple] = []

    monkeypatch.setattr(
        volume_control,
        "apply_manifest_yaml",
        lambda manifest, namespace, context: (applied.append(manifest) or _ok("pvc created")),
    )
    monkeypatch.setattr(
        volume_control,
        "run_kubectl",
        lambda *args, **kwargs: (kubectl_calls.append(args) or _ok("raios-vol-bank-data   Bound   5Gi")),
    )

    create_res = runner.invoke(app, ["volume", "create", "bank-data", "--size", "5Gi"])
    assert create_res.exit_code == 0
    doc = yaml.safe_load(applied[0])
    assert doc["kind"] == "PersistentVolumeClaim"
    assert doc["metadata"]["name"] == "raios-vol-bank-data"
    assert doc["spec"]["resources"]["requests"]["storage"] == "5Gi"

    list_res = runner.invoke(app, ["volume", "list"])
    assert list_res.exit_code == 0
    assert "raios-vol-bank-data" in list_res.stdout

    status_res = runner.invoke(app, ["volume", "status", "bank-data"])
    assert status_res.exit_code == 0

    del_res = runner.invoke(app, ["volume", "delete", "bank-data"])
    assert del_res.exit_code == 0
    assert any("delete" in c and "raios-vol-bank-data" in c for c in kubectl_calls)

    bad_res = runner.invoke(app, ["volume", "create", "Bad_Vol"])
    assert bad_res.exit_code == 1


def test_build_minio_manifests_structure():
    rendered = storage_control.build_minio_manifests(
        namespace="raios-workloads",
        password="minio-secret-password",
        storage_size="5Gi",
        include_secret=True,
    )
    docs = list(yaml.safe_load_all(rendered))
    assert [d["kind"] for d in docs] == ["Secret", "Service", "StatefulSet"]

    secret, svc, sts = docs
    assert secret["metadata"]["name"] == "raios-object-store-credentials"
    assert secret["stringData"]["S3_ENDPOINT"] == "http://raios-object-store.raios-workloads.svc.cluster.local:9000"

    assert svc["metadata"]["name"] == "raios-object-store"
    assert [p["port"] for p in svc["spec"]["ports"]] == [9000, 9001]

    containers = sts["spec"]["template"]["spec"]["containers"]
    assert [c["name"] for c in containers] == ["minio", "mc"]
    assert sts["spec"]["volumeClaimTemplates"][0]["spec"]["resources"]["requests"]["storage"] == "5Gi"


def test_storage_bucket_and_object_roundtrip(tmp_path, monkeypatch):
    applied: list[str] = []
    mc_calls: list[tuple[list[str], str | None]] = []

    monkeypatch.setattr(storage_control, "get_secret_data", lambda *a, **kw: None)
    monkeypatch.setattr(
        storage_control,
        "apply_manifest_yaml",
        lambda manifest, namespace, context: (applied.append(manifest) or _ok("configured")),
    )
    monkeypatch.setattr(
        storage_control,
        "wait_for_statefulset_rollout",
        lambda name, namespace, context, timeout="180s": _ok("rolled out"),
    )

    def fake_exec(target, command, namespace, context, *, container=None, input_text=None):
        assert container == "mc"
        mc_args = command[4:]  # after ["sh", "-c", script, "raios-mc"]
        mc_calls.append((mc_args, input_text))
        if mc_args[0] == "cat":
            return _ok("statement-content\n")
        if mc_args[0] == "ls":
            return _ok("[2026-12-13] 18B statement.txt\n")
        return _ok("ok")

    monkeypatch.setattr(storage_control, "exec_command", fake_exec)

    create_res = runner.invoke(app, ["storage", "create", "statements"])
    assert create_res.exit_code == 0
    assert "Bucket ready: statements" in create_res.stdout
    assert mc_calls[-1][0] == ["mb", "--ignore-existing", "local/statements"]

    sample_file = tmp_path / "statement.txt"
    sample_file.write_text("statement-content\n", encoding="utf-8")

    put_res = runner.invoke(app, ["storage", "put", "statements", "2026/statement.txt", str(sample_file)])
    assert put_res.exit_code == 0
    assert mc_calls[-1] == (["pipe", "local/statements/2026/statement.txt"], "statement-content\n")

    objs_res = runner.invoke(app, ["storage", "objects", "statements"])
    assert objs_res.exit_code == 0
    assert "statement.txt" in objs_res.stdout

    out_file = tmp_path / "downloaded.txt"
    get_res = runner.invoke(app, ["storage", "get", "statements", "2026/statement.txt", "--out", str(out_file)])
    assert get_res.exit_code == 0
    assert out_file.read_text(encoding="utf-8") == "statement-content\n"

    rm_res = runner.invoke(app, ["storage", "rm", "statements", "2026/statement.txt"])
    assert rm_res.exit_code == 0
    assert mc_calls[-1][0] == ["rm", "local/statements/2026/statement.txt"]

    del_res = runner.invoke(app, ["storage", "delete", "statements", "--force"])
    assert del_res.exit_code == 0
    assert mc_calls[-1][0] == ["rb", "--force", "local/statements"]


def test_storage_endpoint_credentials_and_validation(monkeypatch):
    monkeypatch.setattr(
        storage_control,
        "get_secret_data",
        lambda *a, **kw: {
            "S3_ENDPOINT": "http://raios-object-store.raios-workloads.svc.cluster.local:9000",
            "CONSOLE_ENDPOINT": "http://raios-object-store.raios-workloads.svc.cluster.local:9001",
            "AWS_ACCESS_KEY_ID": "raiosadmin",
            "AWS_SECRET_ACCESS_KEY": "secret",
        },
    )

    ep_res = runner.invoke(app, ["storage", "endpoint", "statements"])
    assert ep_res.exit_code == 0
    assert "http://raios-object-store.raios-workloads.svc.cluster.local:9000" in ep_res.stdout
    assert "s3://statements" in ep_res.stdout

    cred_res = runner.invoke(app, ["storage", "credentials"])
    assert cred_res.exit_code == 0
    assert "AWS_ACCESS_KEY_ID" in cred_res.stdout

    bad_res = runner.invoke(app, ["storage", "create", "AB"])
    assert bad_res.exit_code == 1
    assert "Invalid bucket name" in bad_res.stdout
