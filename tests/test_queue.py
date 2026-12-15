import subprocess
import yaml
from typer.testing import CliRunner

from raioscli.main import app
from raioscli.control import queue as queue_control


runner = CliRunner()


def _ok(stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["kubectl"],
        returncode=0,
        stdout=stdout,
        stderr="",
    )


def test_build_redis_queue_manifests_persistent_and_ephemeral():
    persistent = queue_control.build_redis_queue_manifests(
        "transactions",
        namespace="raios-workloads",
        password="pw",
        persist=True,
        storage_size="1Gi",
        include_secret=True,
    )
    docs = list(yaml.safe_load_all(persistent))
    assert [d["kind"] for d in docs] == ["Secret", "Service", "StatefulSet"]
    secret, service, sts = docs
    assert secret["metadata"]["name"] == "raios-queue-transactions-credentials"
    assert secret["stringData"]["QUEUE_KEY"] == "raios:queue:transactions"
    assert service["spec"]["ports"][0]["port"] == 6379
    assert "volumeClaimTemplates" in sts["spec"]
    assert sts["spec"]["volumeClaimTemplates"][0]["spec"]["resources"]["requests"]["storage"] == "1Gi"
    assert "--appendonly yes" in sts["spec"]["template"]["spec"]["containers"][0]["command"][2]

    ephemeral = queue_control.build_redis_queue_manifests(
        "transactions",
        namespace="raios-workloads",
        password="pw",
        persist=False,
        include_secret=False,
    )
    eph_docs = list(yaml.safe_load_all(ephemeral))
    assert [d["kind"] for d in eph_docs] == ["Service", "StatefulSet"]
    eph_sts = eph_docs[1]
    assert "volumeClaimTemplates" not in eph_sts["spec"]
    assert eph_sts["spec"]["template"]["spec"]["volumes"][0] == {"name": "data", "emptyDir": {}}
    assert "--appendonly no" in eph_sts["spec"]["template"]["spec"]["containers"][0]["command"][2]


def test_queue_create_reuses_secret(monkeypatch):
    applied: list[str] = []

    monkeypatch.setattr(queue_control, "get_secret_data", lambda *a, **kw: None)
    monkeypatch.setattr(
        queue_control,
        "apply_manifest_yaml",
        lambda manifest, namespace, context: (applied.append(manifest) or _ok("configured")),
    )
    monkeypatch.setattr(
        queue_control,
        "wait_for_statefulset_rollout",
        lambda name, namespace, context, timeout="120s": _ok("rolled out"),
    )
    monkeypatch.setattr(
        queue_control,
        "get_service_endpoint",
        lambda name, namespace, context: f"{name}.{namespace}.svc.cluster.local:6379",
    )

    res1 = runner.invoke(app, ["queue", "create", "transactions"])
    assert res1.exit_code == 0
    assert "Queue ready : transactions" in res1.stdout
    assert [d["kind"] for d in yaml.safe_load_all(applied[0])] == ["Secret", "Service", "StatefulSet"]

    monkeypatch.setattr(
        queue_control,
        "get_secret_data",
        lambda *a, **kw: {"REDIS_PASSWORD": "existing"},
    )
    res2 = runner.invoke(app, ["queue", "create", "transactions", "--no-persist"])
    assert res2.exit_code == 0
    assert "Reusing existing credentials secret" in res2.stdout
    assert [d["kind"] for d in yaml.safe_load_all(applied[1])] == ["Service", "StatefulSet"]


def test_queue_send_file_and_literal_and_receive(tmp_path, monkeypatch):
    sent_payloads: list[str] = []

    def fake_exec(target, command, namespace, context, *, input_text=None):
        if input_text is not None:
            sent_payloads.append(input_text)
            return _ok(str(len(sent_payloads)))
        if "LPOP" in command[-1]:
            if sent_payloads:
                return _ok(sent_payloads.pop(0) + "\n")
            return _ok("")
        if "LLEN" in command[-1]:
            return _ok(str(len(sent_payloads)))
        return _ok("")

    monkeypatch.setattr(queue_control, "exec_command", fake_exec)

    msg_file = tmp_path / "message.json"
    msg_file.write_text('{"amount": 100, "currency": "USD"}', encoding="utf-8")

    send_file_res = runner.invoke(app, ["queue", "send", "transactions", str(msg_file)])
    assert send_file_res.exit_code == 0
    assert "queue depth: 1" in send_file_res.stdout

    send_lit_res = runner.invoke(app, ["queue", "send", "transactions", "hello-queue"])
    assert send_lit_res.exit_code == 0
    assert "queue depth: 2" in send_lit_res.stdout

    recv1 = runner.invoke(app, ["queue", "receive", "transactions"])
    assert recv1.exit_code == 0
    assert '{"amount": 100, "currency": "USD"}' in recv1.stdout

    recv2 = runner.invoke(app, ["queue", "receive", "transactions"])
    assert recv2.exit_code == 0
    assert "hello-queue" in recv2.stdout

    recv3 = runner.invoke(app, ["queue", "receive", "transactions"])
    assert recv3.exit_code == 0
    assert "is empty" in recv3.stdout


def test_queue_delete_preserves_pvc_by_default(monkeypatch):
    calls: list[tuple] = []
    monkeypatch.setattr(
        queue_control,
        "run_kubectl",
        lambda *args, **kwargs: (calls.append(args) or _ok("deleted")),
    )

    safe_res = runner.invoke(app, ["queue", "delete", "transactions"])
    assert safe_res.exit_code == 0
    assert "PVC and credentials preserved" in safe_res.stdout
    assert not any("pvc" in c for c in calls)
    assert not any("secret" in c for c in calls)

    calls.clear()
    wipe_res = runner.invoke(app, ["queue", "delete", "transactions", "--delete-data"])
    assert wipe_res.exit_code == 0
    assert "deleted with persistent data" in wipe_res.stdout
    assert any("pvc" in c for c in calls)
    assert any("secret" in c for c in calls)


def test_queue_credentials_and_invalid_name(monkeypatch):
    monkeypatch.setattr(
        queue_control,
        "get_secret_data",
        lambda *a, **kw: {
            "REDIS_HOST": "raios-queue-transactions.raios-workloads.svc.cluster.local",
            "REDIS_PORT": "6379",
            "QUEUE_KEY": "raios:queue:transactions",
            "REDIS_PASSWORD": "secret",
            "REDIS_URL": "redis://:secret@raios-queue-transactions.raios-workloads.svc.cluster.local:6379/0",
        },
    )

    cred_res = runner.invoke(app, ["queue", "credentials", "transactions"])
    assert cred_res.exit_code == 0
    assert "REDIS_URL" in cred_res.stdout

    bad_res = runner.invoke(app, ["queue", "create", "Bad_Queue"])
    assert bad_res.exit_code == 1
    assert "Invalid queue name" in bad_res.stdout
