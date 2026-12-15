import re
import time
import typer
import yaml

from raioscli.control.region import get_kube_target
from raioscli.providers.kubernetes import (
    apply_manifest_yaml,
    run_kubectl,
)


DEFAULT_JOB_IMAGE = "busybox:1.36"
_NAME_PATTERN = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")


def validate_job_name(name: str) -> str:
    if not name or len(name) > 40 or not _NAME_PATTERN.match(name):
        print(
            "[RAIOS] Invalid job name. Use lowercase letters, numbers, "
            "and hyphens (max 40 chars), e.g. 'database-migration'."
        )
        raise typer.Exit(code=1)
    return name


def job_resource_name(name: str) -> str:
    return f"raios-job-{name}"


def cronjob_resource_name(name: str) -> str:
    return f"raios-cron-{name}"


def _job_labels(name: str, kind: str) -> dict[str, str]:
    return {
        "app": job_resource_name(name) if kind == "job" else cronjob_resource_name(name),
        "app.kubernetes.io/managed-by": "raios",
        "raios.io/resource-type": "job",
        "raios.io/job": name,
        "raios.io/job-kind": kind,
    }


def build_job_manifest(
    name: str,
    *,
    namespace: str,
    image: str = DEFAULT_JOB_IMAGE,
    command: str = "echo 'RAIOS job completed'",
    backoff_limit: int = 3,
    run_name: str | None = None,
) -> str:
    res_name = run_name or job_resource_name(name)
    labels = _job_labels(name, "job")
    doc = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": res_name,
            "namespace": namespace,
            "labels": labels,
        },
        "spec": {
            "backoffLimit": backoff_limit,
            "template": {
                "metadata": {"labels": labels},
                "spec": {
                    "restartPolicy": "Never",
                    "containers": [
                        {
                            "name": "job",
                            "image": image,
                            "command": ["sh", "-c", command],
                            "resources": {
                                "requests": {"cpu": "50m", "memory": "64Mi"},
                                "limits": {"cpu": "250m", "memory": "256Mi"},
                            },
                        }
                    ],
                },
            },
        },
    }
    return yaml.safe_dump(doc, sort_keys=False)


def build_cronjob_manifest(
    name: str,
    *,
    namespace: str,
    cron: str,
    image: str = DEFAULT_JOB_IMAGE,
    command: str = "echo 'RAIOS scheduled job completed'",
    backoff_limit: int = 3,
) -> str:
    res_name = cronjob_resource_name(name)
    labels = _job_labels(name, "cronjob")
    doc = {
        "apiVersion": "batch/v1",
        "kind": "CronJob",
        "metadata": {
            "name": res_name,
            "namespace": namespace,
            "labels": labels,
        },
        "spec": {
            "schedule": cron,
            "successfulJobsHistoryLimit": 3,
            "failedJobsHistoryLimit": 3,
            "jobTemplate": {
                "metadata": {"labels": labels},
                "spec": {
                    "backoffLimit": backoff_limit,
                    "template": {
                        "metadata": {"labels": labels},
                        "spec": {
                            "restartPolicy": "Never",
                            "containers": [
                                {
                                    "name": "job",
                                    "image": image,
                                    "command": ["sh", "-c", command],
                                    "resources": {
                                        "requests": {"cpu": "50m", "memory": "64Mi"},
                                        "limits": {"cpu": "250m", "memory": "256Mi"},
                                    },
                                }
                            ],
                        },
                    },
                },
            },
        },
    }
    return yaml.safe_dump(doc, sort_keys=False)


def _print_result(result) -> bool:
    if result.stdout:
        print(result.stdout.strip())
    if result.returncode != 0:
        if result.stderr:
            print(result.stderr.strip())
        return False
    return True


def job_create(
    name: str,
    *,
    image: str = DEFAULT_JOB_IMAGE,
    command: str = "echo 'RAIOS job completed'",
    backoff_limit: int = 3,
) -> None:
    validate_job_name(name)
    context, namespace = get_kube_target()
    res_name = job_resource_name(name)

    manifest = build_job_manifest(
        name,
        namespace=namespace,
        image=image,
        command=command,
        backoff_limit=backoff_limit,
    )
    result = apply_manifest_yaml(manifest, namespace=namespace, context=context)
    if not _print_result(result):
        raise typer.Exit(code=1)

    print(f"[RAIOS] Job created: {name} (job/{res_name} in {namespace})")


def job_schedule(
    name: str,
    *,
    cron: str,
    image: str = DEFAULT_JOB_IMAGE,
    command: str = "echo 'RAIOS scheduled job completed'",
    backoff_limit: int = 3,
) -> None:
    validate_job_name(name)
    if len(cron.split()) != 5:
        print(f"[RAIOS] Invalid cron expression '{cron}'. Expected 5 fields, e.g. '0 1 * * *'.")
        raise typer.Exit(code=1)

    context, namespace = get_kube_target()
    res_name = cronjob_resource_name(name)

    manifest = build_cronjob_manifest(
        name,
        namespace=namespace,
        cron=cron,
        image=image,
        command=command,
        backoff_limit=backoff_limit,
    )
    result = apply_manifest_yaml(manifest, namespace=namespace, context=context)
    if not _print_result(result):
        raise typer.Exit(code=1)

    print(f"[RAIOS] CronJob scheduled: {name} ({cron}, cronjob/{res_name} in {namespace})")


def job_run(
    name: str,
    *,
    image: str = DEFAULT_JOB_IMAGE,
    command: str = "echo 'RAIOS job run completed'",
    backoff_limit: int = 3,
) -> None:
    """
    Trigger a new execution of a scheduled CronJob (if one exists) or create
    a timestamped one-time Job run.
    """
    validate_job_name(name)
    context, namespace = get_kube_target()
    cron_name = cronjob_resource_name(name)
    suffix = str(int(time.time()))[-6:]
    run_name = f"{job_resource_name(name)}-{suffix}"

    check_cron = run_kubectl(
        "get",
        "cronjob",
        cron_name,
        "-n",
        namespace,
        context=context,
    )
    if check_cron.returncode == 0:
        res = run_kubectl(
            "create",
            "job",
            f"--from=cronjob/{cron_name}",
            run_name,
            "-n",
            namespace,
            context=context,
        )
        if not _print_result(res):
            raise typer.Exit(code=1)
        print(f"[RAIOS] Triggered job run from CronJob '{name}': job/{run_name}")
        return

    manifest = build_job_manifest(
        name,
        namespace=namespace,
        image=image,
        command=command,
        backoff_limit=backoff_limit,
        run_name=run_name,
    )
    res = apply_manifest_yaml(manifest, namespace=namespace, context=context)
    if not _print_result(res):
        raise typer.Exit(code=1)
    print(f"[RAIOS] Job run started: {name} (job/{run_name} in {namespace})")


def job_list() -> None:
    context, namespace = get_kube_target()
    jobs = run_kubectl(
        "get",
        "jobs,cronjobs",
        "-n",
        namespace,
        "-l",
        "raios.io/resource-type=job",
        "-o",
        "wide",
        context=context,
    )
    if not _print_result(jobs):
        raise typer.Exit(code=1)


def job_status(name: str) -> None:
    validate_job_name(name)
    context, namespace = get_kube_target()
    res = run_kubectl(
        "get",
        "jobs,cronjobs",
        "-n",
        namespace,
        "-l",
        f"raios.io/job={name}",
        "-o",
        "wide",
        context=context,
    )
    if not _print_result(res):
        raise typer.Exit(code=1)


def job_logs(name: str, *, tail: int = 100) -> None:
    validate_job_name(name)
    context, namespace = get_kube_target()
    res = run_kubectl(
        "logs",
        "-n",
        namespace,
        "-l",
        f"raios.io/job={name}",
        f"--tail={tail}",
        context=context,
    )
    if not _print_result(res):
        raise typer.Exit(code=1)


def job_delete(name: str) -> None:
    validate_job_name(name)
    context, namespace = get_kube_target()
    res = run_kubectl(
        "delete",
        "jobs,cronjobs",
        "-n",
        namespace,
        "-l",
        f"raios.io/job={name}",
        "--ignore-not-found=true",
        context=context,
    )
    if not _print_result(res):
        raise typer.Exit(code=1)
    print(f"[RAIOS] Job deleted: {name}")
