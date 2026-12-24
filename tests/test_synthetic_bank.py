import subprocess
import yaml
from typer.testing import CliRunner

from raioscli.bundles import synthetic_bank_app
from raioscli.control import synthetic_bank as sb
from raioscli.main import app


runner = CliRunner()


def _ok(stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["kubectl"],
        returncode=0,
        stdout=stdout,
        stderr="",
    )


def test_build_synthetic_bank_manifests():
    rendered = sb.build_synthetic_bank_manifests(
        workloads_namespace="raios-workloads",
        system_namespace="raios-system",
    )
    docs = list(yaml.safe_load_all(rendered))
    assert [d["kind"] for d in docs] == ["ConfigMap", "Service", "Deployment"]

    cm, svc, dep = docs
    assert cm["metadata"]["name"] == "synthetic-bank-code"
    assert "FastAPI" in cm["data"]["app.py"]
    assert "RAIOS Bank" in cm["data"]["index.html"]
    assert "Active Branch" in cm["data"]["index.html"]

    assert svc["metadata"]["name"] == "synthetic-bank"
    assert svc["spec"]["ports"][0]["port"] == 8000

    container = dep["spec"]["template"]["spec"]["containers"][0]
    secret_refs = [item["secretRef"]["name"] for item in container["envFrom"]]
    assert secret_refs == [
        "raios-db-bank-credentials",
        "raios-queue-transactions-credentials",
        "raios-object-store-credentials",
    ]
    assert "startupProbe" in container
    assert "readinessProbe" in container
    assert "livenessProbe" in container


def test_synthetic_bank_one_click_deploy_and_delete(monkeypatch):
    steps: list[str] = []

    monkeypatch.setattr(sb, "db_create", lambda name, wait=True: steps.append(f"db:{name}"))
    monkeypatch.setattr(sb, "queue_create", lambda name, wait=True: steps.append(f"queue:{name}"))
    monkeypatch.setattr(sb, "storage_create", lambda name, wait=True: steps.append(f"storage:{name}"))
    monkeypatch.setattr(
        sb,
        "apply_manifest_yaml",
        lambda manifest, namespace, context: (steps.append("apply:bank-api") or _ok("configured")),
    )
    monkeypatch.setattr(
        sb,
        "job_schedule",
        lambda name, cron, command: steps.append(f"cron:{name}:{cron}"),
    )
    monkeypatch.setattr(sb, "_floci_is_deployed", lambda system_namespace, context: True)
    monkeypatch.setattr(sb, "function_deploy", lambda name: steps.append(f"fn:{name}"))
    monkeypatch.setattr(
        sb,
        "wait_for_rollout",
        lambda name, namespace, context, timeout="240s": (steps.append(f"rollout:{name}") or _ok("rolled out")),
    )
    monkeypatch.setattr(
        sb,
        "get_service_endpoint",
        lambda name, namespace, context: f"{name}.{namespace}.svc.cluster.local:8000",
    )
    monkeypatch.setattr(
        sb,
        "ensure_ingress_route",
        lambda name, port=8000, namespace=None: f"http://{name}.localhost:8090",
    )

    deploy_res = runner.invoke(app, ["app", "deploy", "synthetic-bank"])
    assert deploy_res.exit_code == 0
    assert "SYNTHETIC BANK DEPLOYED" in deploy_res.stdout
    assert steps == [
        "db:bank",
        "queue:transactions",
        "storage:statements",
        "apply:bank-api",
        "cron:reconciliation:0 2 * * *",
        "fn:process-transfer",
        "rollout:synthetic-bank",
    ]

    deleted: list[str] = []
    monkeypatch.setattr(
        sb,
        "run_kubectl",
        lambda *args, **kwargs: (deleted.append("k8s-delete") or _ok("deleted")),
    )
    monkeypatch.setattr(sb, "job_delete", lambda name: deleted.append(f"job-delete:{name}"))

    del_res = runner.invoke(app, ["app", "delete", "synthetic-bank"])
    assert del_res.exit_code == 0
    assert deleted == ["k8s-delete", "job-delete:reconciliation"]


def test_synthetic_bank_app_health_endpoint():
    assert synthetic_bank_app.health() == {"status": "ok", "service": "synthetic-bank"}
    assert synthetic_bank_app.ready()["status"] == "ready"
