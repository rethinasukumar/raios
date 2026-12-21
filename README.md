# RAIOS — Local Developer Cloud Runtime

**RAIOS** is a free, open-source, persistent **local developer cloud** running on **Docker Desktop Kubernetes**—engineered for a thin, single-laptop footprint with **AWS, GCP, and Azure API compatibility** (via [Floci](https://floci.io)) and **zero-overhead local AI** (via Docker Desktop Model Runner).

> **Core principle:** **RAIOS** is the control plane & pluggable runtime. **Kubernetes** is the execution engine. **Floci** provides multi-cloud API compatibility.

---

## Why RAIOS?

* **Zero Kubernetes YAML for daily dev:** Provision persistent PostgreSQL, FerretDB (MongoDB-compatible NoSQL), Redis, S3-compatible object storage, VM-style Linux compute, custom containers, Jobs/CronJobs, Lambda functions, and Local AI with single commands.
* **Real services, not just mocks:** `aws rds create-db-instance` through the RAIOS AWS Gateway creates a **real persistent Kubernetes PostgreSQL `StatefulSet + PVC`** that appears in `raios db list` and `raios console`—and auto-syncs credentials to Secrets Manager.
* **Persistent by default:** Every stateful service (`db`, `docdb`, `queue`, `storage`, `compute`, `floci`) runs on Kubernetes PVCs and preserves data on `delete` / `destroy` unless `--delete-data` is explicitly passed.
* **Pluggable `RuntimeProvider`:** CLI, Web Console, FastAPI Control Plane, and Protocol Gateways all target a clean `RuntimeProvider` interface (Docker Desktop Kubernetes today; VM/remote runtimes next).

---

## Architecture

```text
  AWS CLI / SDK (:4566)    GCP SDK (:4588)    Azure SDK (:4577)    RAIOS CLI & Web Console (:8080)
           │                      │                   │                          │
           ▼                      ▼                   ▼                          │
 ┌──────────────────────────────────────────────────────────────┐                │
 │                RAIOS Protocol Gateways + Floci               │                │
 │  • AWS Gateway (:4566): RDS -> RAIOS Postgres, rest -> Floci │                │
 │  • GCP (floci-gcp :4588)  • Azure (floci-az :4577)           │                │
 └──────────────────────────────┬───────────────────────────────┘                │
                                ▼                                                ▼
 ┌─────────────────────────────────────────────────────────────────────────────────┐
 │                    RAIOS Control Plane (FastAPI) + RuntimeProvider              │
 │   compute • app • job • function • db • docdb • queue • storage • ai • diagnose │
 └────────────────────────────────────────┬────────────────────────────────────────┘
                                          ▼
                   Docker Desktop Kubernetes (raios-system + raios-workloads)
          PostgreSQL • FerretDB v2 • Redis • Silo S3 • Floci • Docker Model Runner
```

---

## Prerequisites

* **Docker Desktop** (Windows, macOS, or Linux) with **Kubernetes enabled** *(recommended: 4 GB RAM for core services, 8 GB RAM when running `raios ai` alongside the full stack)*
* **Python 3.10+**
* **`kubectl`** and **`docker`** on `PATH`

---

## 5-Minute Quick Start

### 1. Install

```bash
pip install -e ".[controlplane]"
raios version
```

### 2. Verify & Bootstrap Local Region

```bash
raios doctor
raios region init
raios region deploy
raios region status
```

### 3. Deploy the Reference Stack (`Synthetic Bank`)

One command provisions PostgreSQL (`bank`), Redis (`transactions`), Silo/MinIO S3 (`statements`), the Bank API (`synthetic-bank`), and a `reconciliation` CronJob:

```bash
raios app deploy synthetic-bank
raios compute list
```

Access the Bank API Swagger UI locally:

```bash
kubectl -n raios-workloads port-forward svc/synthetic-bank 8000:8000
# Open http://127.0.0.1:8000/docs
```

### 4. Launch the RAIOS Web Console

```bash
raios console
# Console UI  : http://127.0.0.1:8080/console
# OpenAPI API : http://127.0.0.1:8080/docs
```

### 5. Enable AWS Compatibility + RDS Gateway

```bash
raios aws enable
raios function deploy process-transfer
raios function invoke process-transfer --payload '{"amount": 250}'
```

Start the single-command AWS Protocol Gateway (auto-forwards Floci in the background):

```bash
raios aws gateway
```

In a second terminal, use the standard `aws` CLI against `http://127.0.0.1:4566`:

```bash
# PowerShell:
#   $env:AWS_ACCESS_KEY_ID="test"; $env:AWS_SECRET_ACCESS_KEY="test"; $env:AWS_DEFAULT_REGION="us-east-1"
# Bash:
export AWS_ACCESS_KEY_ID=test AWS_SECRET_ACCESS_KEY=test AWS_DEFAULT_REGION=us-east-1

# Intercepted by RAIOS -> creates a real Kubernetes PostgreSQL StatefulSet + PVC:
aws --endpoint-url http://127.0.0.1:4566 rds create-db-instance \
  --db-instance-identifier ledger --db-instance-class db.t3.micro \
  --engine postgres --allocated-storage 1
aws --endpoint-url http://127.0.0.1:4566 rds describe-db-instances
raios db list

# Passed through to Floci:
aws --endpoint-url http://127.0.0.1:4566 secretsmanager list-secrets
aws --endpoint-url http://127.0.0.1:4566 dynamodb list-tables
```

### 6. Optional: Local AI (`RAIOS Intelligence`) & GCP / Azure

```bash
# Local LLM & Embeddings (Docker Desktop Native Model Runner — 0 K8s pod RAM, OpenAI-compatible API)
raios ai enable
raios ai pull ai/smollm2
raios ai chat ai/smollm2 "Explain Kubernetes StatefulSets in one sentence."

# Multi-cloud emulators (opt-in, persistent PVCs)
raios gcp enable     # floci-gcp on port 4588
raios azure enable   # floci-az on port 4577
```

---

## Core Services & Cloud Mapping

| Primitive | RAIOS Engine (Kubernetes + PVC) | AWS (`:4566`) | GCP (`:4588`) | Azure (`:4577`) |
| :--- | :--- | :--- | :--- | :--- |
| **VM-Style Compute** | `StatefulSet + PVC` (`raios compute`) | EC2 | Compute Engine | Virtual Machines |
| **Applications / Containers** | `Deployment + Service` (`raios app --image`) | ECS / App Runner | Cloud Run | Container Apps |
| **Jobs & Cron** | `Job` / `CronJob` (`raios job`) | Batch / EventBridge | Cloud Run Jobs | Container Apps Jobs |
| **Functions** | Floci K8s Pod Executor (`raios function`) | Lambda | Cloud Functions | Azure Functions |
| **Relational DB** | PostgreSQL `StatefulSet + PVC` (`raios db`) | **RDS** *(via Gateway)* | Cloud SQL | Azure PostgreSQL |
| **Document DB (NoSQL)** | FerretDB v2 + DocumentDB `StatefulSet + PVC` (`raios docdb`) | DocumentDB / DynamoDB | Firestore (MongoDB) | Cosmos DB (MongoDB) |
| **Object Storage** | Silo / MinIO `StatefulSet + PVC` (`raios storage`) | S3 | Cloud Storage | Blob Storage |
| **Block Volumes** | Kubernetes `PVC` (`raios volume`) | EBS | Persistent Disk | Managed Disk |
| **Queues** | Redis `StatefulSet + PVC` (`raios queue`) | SQS | Pub/Sub | Service Bus / Queue |
| **Secrets** | K8s Secrets + Floci Sync | Secrets Manager | Secret Manager | Key Vault |
| **Local AI** | Docker Model Runner *(or Ollama PVC)* (`raios ai`) | Bedrock / OpenAI `/v1` | Vertex AI | Azure OpenAI |
| **Observability & Metrics** | `raios logs`, `raios diagnose`, `raios metrics` (~30 MiB) | CloudWatch Logs & Metrics | Cloud Logging & Monitoring | Azure Monitor |
| **Snapshots & Backups** | `raios snapshot` (SHA-256 + portable `.tar.gz`) | AWS Backup / RDS Snapshots | Snapshots / Backups | Azure Backup |
| **Ingress & Local DNS** | Caddy `LoadBalancer` (`raios ingress`, `*.localhost`) | ALB / Route 53 | Cloud Load Balancing / DNS | App Gateway / Azure DNS |
| **Zero-Trust & Landing Zone** | `raios ztrust`, `raios sg`, `raios iam` (`dev`/`prod` PSS, NetPol, RBAC, custom roles) | IAM / Control Tower / VPC & SG | Cloud IAM / Org Policies / VPC | Entra ID / Landing Zones / NSG |
| **Multi-Laptop Federation** | `raios fiber` (WireGuard / Tailscale / Headscale mesh, `amd64 ↔ arm64` failover) | Transit Gateway / Global | Cloud Interconnect | Virtual WAN |

---

## CLI Command Reference

| Group | Commands |
| :--- | :--- |
| **Environment** | `raios doctor`, `raios version`, `raios console [--port 8080]`, `raios logs <name>`, `raios diagnose <name>` |
| **Region & Nodes** | `raios region init\|show\|deploy\|status\|start\|stop\|restart\|destroy [--delete-data]`, `raios node list\|show\|status\|workloads` |
| **Compute** | `raios compute create\|start\|stop\|ssh\|list\|delete`, `raios app deploy [--image]\|list\|status\|logs\|scale\|restart\|delete`, `raios job create\|schedule\|run\|list\|status\|logs\|delete`, `raios function deploy\|list\|status\|invoke\|logs\|delete` |
| **Visibility** | `raios compute list`, `raios workload show <name>`, `raios workload events <name>` |
| **Core Services** | `raios db create\|list\|status\|credentials\|connect\|logs\|restart\|delete`, `raios docdb create\|list\|status\|credentials\|connect\|logs\|restart\|delete`, `raios queue create\|list\|status\|credentials\|send\|receive\|logs\|restart\|delete`, `raios storage create\|list\|status\|credentials\|endpoint\|put\|get\|objects\|rm\|delete`, `raios volume create\|list\|status\|delete`, `raios snapshot create\|list\|show\|restore\|export\|import\|delete` |
| **Networking & Security** | `raios ingress enable\|expose\|list\|delete\|disable`, `raios sg list\|allow\|delete`, `raios iam user\|role`, `raios ztrust landing-zone\|check\|audit`, `raios metrics enable\|status\|show\|disable` |
| **Federation (Fiber)** | `raios fiber init\|status\|peer add\|list\|remove\|deploy\|failover` *(note: build custom images multi-arch via `docker buildx --platform linux/amd64,linux/arm64`)* |
| **Intelligence** | `raios ai enable\|status\|endpoint\|pull\|models\|chat\|disable [--delete-data]` |
| **Multi-Cloud** | `raios aws enable\|status\|endpoint\|services\|gateway\|disable`, `raios gcp enable\|status\|endpoint\|services\|disable`, `raios azure enable\|status\|endpoint\|services\|disable` |

---

## Design Decisions & Tradeoffs

* **Gateway Proxy vs. Forking Floci:** Intercepting AWS RDS at the HTTP/XML gateway keeps RAIOS decoupled from upstream Floci releases while backing RDS with real Kubernetes PostgreSQL PVCs (no Docker socket required).
* **Safe-by-Default Persistence:** `db delete`, `queue delete`, `ai disable`, `aws disable`, and `region destroy` preserve PVCs unless `--delete-data` is passed.
* **`Recreate` Deployment Strategy for Floci:** Floci's hybrid persistence uses an exclusive `.floci.lock` file on `/app/data`; `Recreate` guarantees zero lock contention across pod restarts.
* **Honest Compatibility Scope:** `raios aws services`, `raios gcp services`, and `raios azure services` list only verified scopes rather than claiming 100% cloud parity.

---

## Testing

```bash
pip install -e ".[controlplane,dev]"
pytest -v
```

---

## Roadmap

* **`v0.2.0`:** Docker Desktop Kubernetes runtime, Core Services (`compute`, `app`, `job`, `function`, `db`, `docdb`, `queue`, `storage`, `volume`), `Synthetic Bank`, persistent AWS/GCP/Azure Floci compatibility, AWS RDS Protocol Gateway, `RAIOS Intelligence` (Docker Model Runner) + `raios diagnose`, Web Console.
* **`v0.3.0`:** Region Hibernate/Resume (`start`/`stop`/`restart`), Free SHA-256 **Snapshots & Portable Backups** (`raios snapshot`), Ultra-Thin **Metrics** (`metrics-server` + Console SVG sparklines), **Local Ingress & DNS** (Caddy `*.localhost` / `*.nip.io`), AWS-style **VPC & Security Groups** (`raios sg`), non-root `raios-user` compute, **RAIOS IAM** (users & custom roles), and **`RAIOS ZTrust` + `Landing Zone`**.
* **`v0.4.0` (Current):** **`RAIOS Fiber`** — Multi-laptop WireGuard/Tailscale/Headscale encrypted federation, Zero-Trust Bearer-token Control Plane pairing, remote `--region` deploy, and cross-architecture (`amd64` ↔ `arm64`) live failover using logical SHA-256 snapshots.
* **`v0.5.0` (Next):** **MySQL / MariaDB** (`raios db --engine mysql`) + **`RAIOS Lakehouse`** (in-process **DuckDB** querying Parquet/CSV/JSON directly from Silo S3 — AWS Athena / GCP BigQuery / Azure Synapse equivalent).

> The original Hyper-V VM runtime prototype is preserved under Git tag `archive/hyperv-runtime`.
