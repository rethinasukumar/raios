import json
import socket
import subprocess
import time
from typing import Optional
import urllib.request
import typer
import yaml

from raioscli.control.region import get_kube_target
from raioscli.providers.kubernetes import (
    apply_manifest_yaml,
    exec_command,
    get_service_endpoint,
    run_docker,
    run_kubectl,
    wait_for_statefulset_rollout,
)


# Default backend: Docker Desktop native Model Runner (zero K8s pod overhead)
DEFAULT_AI_BACKEND = "dmr"
DMR_PORT = 12434
DMR_HOST_ENDPOINT = f"http://127.0.0.1:{DMR_PORT}/engines/v1"
DMR_CLUSTER_ENDPOINT = "http://model-runner.docker.internal/engines/v1"
DEFAULT_DMR_MODEL = "ai/smollm2"

# Optional in-cluster Ollama backend (for non-Docker-Desktop Kubernetes clusters)
OLLAMA_IMAGE = "ollama/ollama:latest"
AI_RESOURCE_NAME = "raios-ai"
AI_PORT = 11434


def ai_endpoint_url(namespace: str, *, backend: str = DEFAULT_AI_BACKEND) -> str:
    if backend == "dmr":
        return DMR_CLUSTER_ENDPOINT
    return f"http://{AI_RESOURCE_NAME}.{namespace}.svc.cluster.local:{AI_PORT}/v1"


def _direct_opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def dmr_available(port: int = DMR_PORT, timeout: float = 2.0) -> bool:
    req = urllib.request.Request(f"http://127.0.0.1:{port}/engines/v1/models", method="GET")
    try:
        with _direct_opener().open(req, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def dmr_list_model_names(port: int = DMR_PORT) -> list[str]:
    req = urllib.request.Request(f"http://127.0.0.1:{port}/engines/v1/models", method="GET")
    try:
        with _direct_opener().open(req, timeout=3.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
            return [m.get("id", "") for m in (payload.get("data") or []) if m.get("id")]
    except Exception:
        pass

    res = run_docker("model", "list")
    if res.returncode != 0 or not res.stdout.strip():
        return []
    lines = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    return [line.split()[0] for line in lines[1:] if line.split()]


def post_dmr_chat(
    model: str,
    prompt: str,
    *,
    port: int = DMR_PORT,
    timeout: int = 120,
    max_tokens: int = 256,
    temperature: float = 0.7,
) -> str:
    payload = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/engines/v1/chat/completions",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer docker",
        },
        method="POST",
    )
    with _direct_opener().open(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        choices = data.get("choices") or []
        if not choices:
            return ""
        msg = choices[0].get("message") or {}
        return str(msg.get("content", "")).strip()


# --------------------------------------------------
# Optional In-Cluster Ollama Backend
# --------------------------------------------------


def build_ollama_manifests(
    *,
    namespace: str,
    image: str = OLLAMA_IMAGE,
    storage_size: str = "5Gi",
) -> str:
    """
    Build Kubernetes YAML manifests (ClusterIP Service, StatefulSet + PVC)
    for optional in-cluster Ollama inference.
    """
    labels = {
        "app": AI_RESOURCE_NAME,
        "app.kubernetes.io/managed-by": "raios",
        "raios.io/resource-type": "intelligence",
        "raios.io/engine": "ollama",
    }

    docs = [
        {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {
                "name": AI_RESOURCE_NAME,
                "namespace": namespace,
                "labels": labels,
            },
            "spec": {
                "type": "ClusterIP",
                "selector": {"app": AI_RESOURCE_NAME},
                "ports": [{"name": "http", "port": AI_PORT, "targetPort": "http"}],
            },
        },
        {
            "apiVersion": "apps/v1",
            "kind": "StatefulSet",
            "metadata": {
                "name": AI_RESOURCE_NAME,
                "namespace": namespace,
                "labels": labels,
            },
            "spec": {
                "serviceName": AI_RESOURCE_NAME,
                "replicas": 1,
                "selector": {"matchLabels": {"app": AI_RESOURCE_NAME}},
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "containers": [
                            {
                                "name": "ollama",
                                "image": image,
                                "ports": [{"name": "http", "containerPort": AI_PORT}],
                                "env": [
                                    {"name": "OLLAMA_HOST", "value": f"0.0.0.0:{AI_PORT}"},
                                    {"name": "OLLAMA_NUM_PARALLEL", "value": "1"},
                                    {"name": "OLLAMA_MAX_LOADED_MODELS", "value": "1"},
                                ],
                                "resources": {
                                    "requests": {"cpu": "200m", "memory": "256Mi"},
                                    "limits": {"memory": "2Gi"},
                                },
                                "readinessProbe": {
                                    "httpGet": {"path": "/api/tags", "port": "http"},
                                    "initialDelaySeconds": 5,
                                    "periodSeconds": 10,
                                    "timeoutSeconds": 5,
                                    "failureThreshold": 6,
                                },
                                "livenessProbe": {
                                    "httpGet": {"path": "/api/tags", "port": "http"},
                                    "initialDelaySeconds": 20,
                                    "periodSeconds": 20,
                                    "timeoutSeconds": 5,
                                    "failureThreshold": 6,
                                },
                                "volumeMounts": [{"name": "models", "mountPath": "/root/.ollama"}],
                            }
                        ]
                    },
                },
                "volumeClaimTemplates": [
                    {
                        "metadata": {"name": "models", "labels": labels},
                        "spec": {
                            "accessModes": ["ReadWriteOnce"],
                            "resources": {"requests": {"storage": storage_size}},
                        },
                    }
                ],
            },
        },
    ]

    return yaml.safe_dump_all(docs, sort_keys=False)


def _print_result(result) -> bool:
    if result.stdout:
        print(result.stdout.strip())
    if result.returncode != 0:
        if result.stderr:
            print(result.stderr.strip())
        return False
    return True


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _post_ollama_generate(
    port: int,
    model: str,
    prompt: str,
    timeout: int = 180,
    max_tokens: int = 256,
    echo: bool = True,
    temperature: float = 0.7,
) -> str:
    payload = json.dumps(
        {
            "model": model,
            "prompt": prompt,
            "stream": True,
            "options": {
                "num_predict": max_tokens,
                "num_ctx": 1024,
                "temperature": temperature,
                "repeat_penalty": 1.2,
            },
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/generate",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    chunks: list[str] = []
    with _direct_opener().open(req, timeout=timeout) as resp:
        for raw_line in resp:
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                part = json.loads(line)
            except json.JSONDecodeError:
                continue
            token = str(part.get("response", ""))
            if token:
                if echo:
                    print(token, end="", flush=True)
                chunks.append(token)
            if part.get("done"):
                break
    if echo and chunks:
        print()
    return "".join(chunks).strip()


# --------------------------------------------------
# Public CLI Operations
# --------------------------------------------------


def ai_enable(
    *,
    backend: str = DEFAULT_AI_BACKEND,
    image: str = OLLAMA_IMAGE,
    size: str = "5Gi",
    wait: bool = True,
    timeout: str = "180s",
) -> None:
    if backend == "dmr":
        res = run_docker("desktop", "enable", "model-runner", f"--tcp={DMR_PORT}")
        if res.stdout:
            print(res.stdout.strip())

        ready = dmr_available()
        if not ready and res.returncode != 0:
            if res.stderr:
                print(res.stderr.strip())
            print(
                "[RAIOS] Tip: enable Model Runner + Host-side TCP support (port 12434) "
                "in Docker Desktop -> Settings -> AI."
            )
            raise typer.Exit(code=1)

        print()
        print("RAIOS INTELLIGENCE ENABLED (Docker Model Runner)")
        print("-" * 56)
        print("Backend           : Docker Desktop Native Model Runner (0 K8s pod RAM)")
        print(f"Host OpenAI URL   : {DMR_HOST_ENDPOINT}")
        print(f"Cluster OpenAI URL: {DMR_CLUSTER_ENDPOINT}")
        print(f"Next step         : raios ai pull {DEFAULT_DMR_MODEL}")
        print()
        return

    context, namespace = get_kube_target()
    manifest = build_ollama_manifests(namespace=namespace, image=image, storage_size=size)

    res = apply_manifest_yaml(manifest, namespace=namespace, context=context)
    if not _print_result(res):
        raise typer.Exit(code=1)

    if wait:
        print(f"[RAIOS] Waiting for Ollama (statefulset/{AI_RESOURCE_NAME})...")
        rollout = wait_for_statefulset_rollout(
            AI_RESOURCE_NAME,
            namespace=namespace,
            context=context,
            timeout=timeout,
        )
        if not _print_result(rollout):
            raise typer.Exit(code=1)

    print()
    print("RAIOS INTELLIGENCE ENABLED (Ollama in Kubernetes)")
    print("-" * 56)
    print(f"Engine            : {image}")
    print(f"Model Storage PVC : {size} (persisted at /root/.ollama)")
    print(f"OpenAI Endpoint   : {ai_endpoint_url(namespace, backend='ollama')}")
    print()


def ai_status(*, backend: str = DEFAULT_AI_BACKEND) -> None:
    if backend == "dmr":
        ok = dmr_available()
        models = dmr_list_model_names() if ok else []
        print()
        print("RAIOS INTELLIGENCE STATUS (Docker Model Runner)")
        print("-" * 56)
        print(f"State             : {'Ready' if ok else 'Unavailable'}")
        print(f"Host OpenAI URL   : {DMR_HOST_ENDPOINT}")
        print(f"Cluster OpenAI URL: {DMR_CLUSTER_ENDPOINT}")
        print(f"Models Loaded     : {', '.join(models) if models else 'none'}")
        print()
        if not ok:
            raise typer.Exit(code=1)
        return

    context, namespace = get_kube_target()
    sts = run_kubectl(
        "get",
        "statefulset",
        AI_RESOURCE_NAME,
        "-n",
        namespace,
        "-o",
        "wide",
        context=context,
    )
    if not _print_result(sts):
        raise typer.Exit(code=1)

    svc = get_service_endpoint(AI_RESOURCE_NAME, namespace=namespace, context=context)
    print()
    print(f"OpenAI Endpoint : {ai_endpoint_url(namespace, backend='ollama')}")
    if svc:
        print(f"Cluster Service : {svc}")


def ai_endpoint(*, backend: str = DEFAULT_AI_BACKEND) -> None:
    if backend == "dmr":
        print(f"Host OpenAI URL    : {DMR_HOST_ENDPOINT}")
        print(f"Cluster OpenAI URL : {DMR_CLUSTER_ENDPOINT}")
        return

    _, namespace = get_kube_target()
    print(f"OpenAI-Compatible URL : {ai_endpoint_url(namespace, backend='ollama')}")
    print(f"Host Local URL        : http://127.0.0.1:{AI_PORT}/v1")


def ai_pull(model: str, *, backend: str = DEFAULT_AI_BACKEND) -> None:
    if backend == "dmr":
        print(f"[RAIOS] Pulling model '{model}' via Docker Model Runner...")
        res = run_docker("model", "pull", model)
        if not _print_result(res):
            raise typer.Exit(code=1)
        print(f"[RAIOS] Model ready: {model}")
        return

    context, namespace = get_kube_target()
    print(f"[RAIOS] Pulling model '{model}' into Ollama PVC...")
    res = exec_command(
        f"statefulset/{AI_RESOURCE_NAME}",
        ["ollama", "pull", model],
        namespace=namespace,
        context=context,
    )
    if not _print_result(res):
        raise typer.Exit(code=1)
    print(f"[RAIOS] Model ready: {model}")


def ai_models(*, backend: str = DEFAULT_AI_BACKEND) -> None:
    if backend == "dmr":
        res = run_docker("model", "list")
        if not _print_result(res):
            raise typer.Exit(code=1)
        return

    context, namespace = get_kube_target()
    res = exec_command(
        f"statefulset/{AI_RESOURCE_NAME}",
        ["ollama", "list"],
        namespace=namespace,
        context=context,
    )
    if not _print_result(res):
        raise typer.Exit(code=1)


def ai_list_model_names(*, backend: str = DEFAULT_AI_BACKEND) -> list[str]:
    if backend == "dmr":
        return dmr_list_model_names()

    context, namespace = get_kube_target()
    res = exec_command(
        f"statefulset/{AI_RESOURCE_NAME}",
        ["ollama", "list"],
        namespace=namespace,
        context=context,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return []
    lines = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    return [line.split()[0] for line in lines[1:] if line.split()]


def ai_chat(model: str, prompt: str, *, backend: str = DEFAULT_AI_BACKEND) -> None:
    if backend == "dmr":
        try:
            answer = post_dmr_chat(model, prompt)
            print(answer or "(empty response)")
        except Exception as exc:
            print(f"[RAIOS] Docker Model Runner chat failed: {exc}")
            print("[RAIOS] Ensure Model Runner is enabled ('raios ai enable') and the model is pulled.")
            raise typer.Exit(code=1)
        return

    context, namespace = get_kube_target()
    local_port = _find_free_port()
    cmd = ["kubectl"]
    if context:
        cmd.extend(["--context", context])
    cmd.extend(["-n", namespace, "port-forward", f"svc/{AI_RESOURCE_NAME}", f"{local_port}:{AI_PORT}"])

    from raioscli.providers.kubernetes import hidden_subprocess_kwargs

    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            **hidden_subprocess_kwargs(),
        )
    except FileNotFoundError:
        print("[RAIOS] Command not found: kubectl")
        raise typer.Exit(code=1)

    try:
        ready = False
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                err = (proc.stderr.read() if proc.stderr else "").strip()
                print(f"[RAIOS] Failed to reach Ollama: {err}")
                raise typer.Exit(code=1)
            try:
                with socket.create_connection(("127.0.0.1", local_port), timeout=0.25):
                    ready = True
                    break
            except OSError:
                time.sleep(0.2)
        if not ready:
            print("[RAIOS] Timed out connecting to svc/raios-ai.")
            raise typer.Exit(code=1)

        answer = _post_ollama_generate(local_port, model, prompt)
        if not answer:
            print("(empty response)")
    except typer.Exit:
        raise
    except Exception as exc:
        print(f"[RAIOS] AI chat failed: {exc}")
        raise typer.Exit(code=1)
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()


def ai_disable(*, backend: str = DEFAULT_AI_BACKEND, delete_data: bool = False) -> None:
    if backend == "dmr":
        res = run_docker("desktop", "disable", "model-runner")
        if res.returncode == 0:
            print("[RAIOS] Docker Desktop Model Runner disabled.")
        else:
            print("[RAIOS] Docker Model Runner is managed via Docker Desktop -> Settings -> AI.")
        return

    context, namespace = get_kube_target()
    res = run_kubectl(
        "delete",
        "statefulset,service",
        AI_RESOURCE_NAME,
        "-n",
        namespace,
        "--ignore-not-found=true",
        context=context,
    )
    if not _print_result(res):
        raise typer.Exit(code=1)

    if delete_data:
        pvc_res = run_kubectl(
            "delete",
            "pvc",
            "-n",
            namespace,
            "-l",
            "raios.io/resource-type=intelligence",
            "--ignore-not-found=true",
            context=context,
        )
        if not _print_result(pvc_res):
            raise typer.Exit(code=1)
        print("[RAIOS] Ollama disabled and model PVC deleted.")
    else:
        print("[RAIOS] Ollama disabled (downloaded models PVC preserved; pass --delete-data to wipe).")
