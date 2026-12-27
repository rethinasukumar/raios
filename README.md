<p align="center">
  <img src="docs/raios-logo.jpg" alt="RAIOS — Your Personal Distributed Cloud" width="380" />
</p>

<h1 align="center">RAIOS — Your Personal Distributed Cloud</h1>
<p align="center"><strong>Many Machines. One Persistent Cloud. <em>Don't Mock the Cloud. Run It.</em></strong></p>

**RAIOS** is an Apache 2.0, persistent **personal distributed cloud** running on **Docker Desktop Kubernetes** — start on one laptop (~464 MiB RAM for the full stack) and scale across your own Windows (`amd64`) and macOS (`arm64`) machines with **RAIOS Fiber**, **AWS / GCP / Azure API compatibility** (via [Floci](https://floci.io)), **RAIOS ZTrust**, and **zero-K8s-RAM local AI** (via Docker Desktop Model Runner).

> **Core principle:** **RAIOS** is the control plane & pluggable runtime. **Kubernetes** is the execution engine. **Floci** provides multi-cloud API compatibility.
>
> **Disclaimer:** RAIOS is a personal open-source project for learning, development, and experimentation. Not for production use. Not affiliated with my employer. Provided as-is under Apache 2.0 with no warranty.

---

## Why RAIOS?

* **Zero Kubernetes YAML for daily dev:** Provision persistent PostgreSQL (with **0-MiB RDS Performance Insights**), FerretDB (MongoDB-compatible NoSQL), Redis, S3 object storage, Private OCI Container Registry (`localhost:5000`), VM-style Linux compute (`raios-user`), custom containers, Jobs/CronJobs, Lambda functions, Custom VPCs & Security Groups, and Local AI with single commands.
* **Real services, not just mocks:** `aws rds create-db-instance` through the RAIOS AWS Gateway creates a **real persistent Kubernetes PostgreSQL `StatefulSet + PVC`** that appears in `raios db list` and `raios console`—and auto-syncs credentials to Secrets Manager.
* **Persistent & frugal by default:** Every stateful service runs on Kubernetes PVCs (preserved on `delete`/`destroy` unless `--delete-data` is passed). The entire running reference stack (Floci + MinIO S3 + PostgreSQL + Redis + Caddy Ingress + Private Registry + Ubuntu VM + Bank API) runs in **~464 MiB RAM and 1% CPU**.
* **Multi-laptop federated cloud (`RAIOS Fiber`):** Pair Windows (`amd64`) and macOS (`arm64`) laptops over WireGuard/Tailscale/Headscale for cross-architecture SHA-256 failover, multi-region scaling, and automatic Caddy HTTP failover.

---

## Live Demo: Cross-Arch Failover (29.6s) & Multi-Region Scale (304ms)

[![Watch Live Windows amd64 to MacBook arm64 Failover Demo](docs/demo-poster.jpg)](https://getraios.io/#live-demo)
*Click above to watch the unedited live failover & multi-region scale video on [getraios.io/#live-demo](https://getraios.io/#live-demo).*

### In Plain English: One Private Cloud, Three Everyday Demos (3-Cube Catalog)

| 1. Primary Branch — Windows (`ap-sg-1 / amd64`) | 2. Backup Branch — MacBook (`us-west-1 / arm64`) |
| :---: | :---: |
| ![RAIOS Bank Primary Branch](docs/screenshots/raios-bank-primary.jpg) | ![RAIOS Bank Backup Branch](docs/screenshots/raios-bank-backup.jpg) |

* **Cube 1 — `raios app deploy synthetic-bank` (*RAIOS Bank*):** Online banking UI + PostgreSQL + Redis + S3 + cross-laptop Fiber failover (`http://synthetic-bank.localhost:8090/`).
* **Cube 2 — `raios app deploy plant-dna` (*Plant DNA Detective*):** Deterministic synthetic plant FASTA sequence comparison (`A/T/C/G`), SHA-256 checksums, and S3 report archival (`http://plant-dna.localhost:8090/`).
* **Cube 3 — `raios app deploy space-lab` (*Moon Photo Explorer*):** Local deterministic lunar image enhancement (contrast, sharpness, denoise, zoom) with Before/After slider & S3 archival (`http://space-lab.localhost:8090/`).

---

## Live Console & Real Footprint (~464 MiB Total RAM)

![RAIOS Web Console Overview](docs/screenshots/console-overview.png)

| Live Metrics (464 MiB Full Stack) | RDS Performance Insights (0 MiB RAM) |
| :---: | :---: |
| ![RAIOS Metrics 464 MiB](docs/screenshots/metrics-464mi.jpg) | ![RAIOS RDS Performance Insights](docs/screenshots/rds-insights.png) |

| VPC & Security Groups (`+ Create VPC`) | ZTrust & Landing Zone (`95/100` + IAM) |
| :---: | :---: |
| ![RAIOS VPC and Security Groups](docs/screenshots/vpc-security-groups.jpg) | ![RAIOS ZTrust and IAM](docs/screenshots/ztrust-iam.jpg) |

### Measured Single-Laptop Footprint (`raios metrics show`)

| Component | Live RAM | Live CPU | Notes |
| :--- | :---: | :---: | :--- |
| **Floci (AWS Gateway)** | `182 MiB` | `5m` | Hybrid PVC persistence (`:4566`) |
| **Silo / MinIO S3** | `134 MiB` | `2m` | S3-compatible object storage + PVC |
| **Synthetic Bank API** | `51 MiB` | `5m` | FastAPI reference app |
| **Caddy Local Ingress & DNS** | `29 MiB` | `1m` | `*.localhost` / `*.nip.io` + Global Failover |
| **PostgreSQL 16** | `23 MiB` | `3m` | StatefulSet + PVC + on-demand `pg_stat` Insights |
| **Private OCI Registry** | `17 MiB` | `1m` | `registry:2` on `localhost:5000` + 5Gi PVC |
| **Redis 7 Queue** | `11 MiB` | `10m` | Persistent queue + PVC |
| **Ubuntu Compute VM** | `3 MiB` | `0m` | Non-root `raios-user` + persistent `/workspace` |
| **VPC / SG / ZTrust / IAM / RDS Insights / AI** | `0 MiB` | `0m` | Native K8s objects + on-demand `psql` + host Model Runner |
| **Total Running Cloud Stack** | **~464 MiB** | **27m (~1%)** | Measured live on Docker Desktop Kubernetes |

---

## When to Use What (Honest Comparison)

RAIOS is not trying to replace specialized tools at their own strengths — each tool shines in a different workflow:

| Tool | Best For | Real Persistent DB/S3/VMs? | Web Console & Guardrails (VPC/SG/IAM) | Multi-Cloud & Multi-Laptop | License / Persistence |
| :--- | :--- | :---: | :---: | :---: | :--- |
| **RAIOS (`v0.4.1`)** | All-in-one personal developer cloud on a laptop | **Yes** (K8s PVCs: Postgres, FerretDB, Redis, MinIO, OCI Registry) | **Yes** (Dark Console, VPCs, SGs, ZTrust 0–100, IAM, RDS Insights) | **Yes** (AWS/GCP/Azure + `amd64 ↔ arm64` Fiber failover) | **Apache 2.0** (free persistence & snapshots) |
| **AWS Emulator** (`aws/aws-emulator`) | Official fast AWS SDK/CLI mock for CI & AI agent loops | No (ephemeral in-memory state) | No (CLI / HTTPS endpoint `:9297`) | AWS-only, single-node | **CC0 1.0** (free, official AWS models) |
| **LocalStack** | Deepest 3rd-party AWS API breadth (CFN, Step Functions, Cognito) | Emulated (RDS/EKS/persistence on paid tiers) | Paid web app | AWS-only | Mixed (Core free; Pro/Team paid) |
| **Docker Compose** | Simple 2–5 container local dev with zero K8s | Manual YAML per project | No | Single host | **Apache 2.0** |
| **Minikube / Kind** | Testing raw Kubernetes clusters, versions & CNIs | You wire everything yourself | Dashboard add-on only | Single-host K8s | **Apache 2.0** |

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

### 1. Install (One Line)

```bash
# Recommended (isolated CLI install — includes Web Console & Control Plane):
pipx install git+https://github.com/rethinasukumar/raios.git

# Or via pip:
pip install git+https://github.com/rethinasukumar/raios.git

# Or 1-line installer (macOS / Linux):
curl -fsSL https://getraios.io/install.sh | sh

# Windows PowerShell:
irm https://getraios.io/install.ps1 | iex

raios version
```

### 2. Verify, Bootstrap & Hibernate/Resume Local Region

```bash
raios doctor
raios region init --name us-east-1  # Any custom region name (e.g. eu-central-1, ap-sg-1; default: ap-sg-1)
raios region deploy
raios region status

# Day-2 lifecycle (scales workloads to 0 while keeping all PVCs & data intact):
raios region stop                 # Hibernate region to free laptop RAM
raios region start                # Resume all workloads + Web Console
raios region restart              # Clean rolling restart of all workloads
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
| **Relational DB** | PostgreSQL 16 & MySQL/MariaDB 11.4 `StatefulSet + PVC` (`raios db --engine` + `insights`) | **RDS** + Performance Insights | Cloud SQL | Azure PostgreSQL / MySQL |
| **Lakehouse / SQL Analytics** | In-process **DuckDB** over Silo S3 (`raios lakehouse`, `0 MiB` K8s RAM) | **Athena** | **BigQuery** | **Synapse Analytics** |
| **Document DB (NoSQL)** | FerretDB v2 + DocumentDB `StatefulSet + PVC` (`raios docdb`) | DocumentDB / DynamoDB | Firestore (MongoDB) | Cosmos DB (MongoDB) |
| **Object Storage** | Silo / MinIO `StatefulSet + PVC` (`raios storage`) | S3 | Cloud Storage | Blob Storage |
| **Container Registry** | Private OCI `registry:2` (`raios registry`, `localhost:5000`) | ECR | Artifact Registry | ACR |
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
| **Environment** | `raios doctor`, `raios version`, `raios console [--host 0.0.0.0 --port 8080]`, `raios logs <name>`, `raios diagnose <name> [--no-ai]` |
| **Region & Nodes** | `raios region init [--name <region>]\|show\|deploy\|status\|start\|stop\|restart\|destroy [--delete-data]`, `raios node list\|show\|status\|workloads` |
| **Compute** | `raios compute create\|start\|stop\|ssh [--root]\|list\|delete`, `raios app deploy [--image --vpc]\|shell [--root]\|list\|status\|logs\|scale\|restart\|delete`, `raios autoscale set\|list\|delete`, `raios job create\|schedule\|run\|list\|status\|logs\|delete`, `raios function deploy\|list\|status\|invoke\|logs\|delete` |
| **Visibility** | `raios compute list`, `raios workload show <name>`, `raios workload events <name>` |
| **Core Services** | `raios db create [--engine postgres\|mysql]\|list\|status\|insights\|credentials\|connect\|logs\|restart\|delete`, `raios lakehouse status\|tables\|query`, `raios docdb create\|list\|status\|insights\|credentials\|connect\|logs\|restart\|delete`, `raios queue create\|list\|status\|credentials\|send\|receive\|logs\|restart\|delete`, `raios storage create\|list\|status\|credentials\|endpoint\|put\|get\|objects\|rm\|delete`, `raios registry enable\|list\|status\|disable`, `raios volume create\|list\|status\|delete`, `raios snapshot create\|list\|show\|restore\|export\|import\|delete` |
| **Networking & Security** | `raios ingress enable\|expose [--peers --policy]\|list\|delete\|disable`, `raios sg list\|allow\|delete\|vpc-create\|vpc-delete`, `raios iam user create\|list\|delete`, `raios iam role create\|assign\|list\|delete`, `raios ztrust landing-zone deploy\|status\|create\|delete\|destroy`, `raios ztrust check\|audit`, `raios metrics enable\|status\|show\|disable` |
| **Federation (Fiber)** | `raios fiber init\|status\|peer add\|list\|remove\|deploy\|scale\|failover` *(note: build custom images multi-arch via `docker buildx --platform linux/amd64,linux/arm64`)* |
| **Intelligence** | `raios ai enable\|status\|endpoint\|pull\|models\|chat\|disable [--delete-data]` |
| **Multi-Cloud** | `raios aws enable\|status\|endpoint\|services\|gateway\|disable`, `raios gcp enable\|status\|endpoint\|services\|disable`, `raios azure enable\|status\|endpoint\|services\|disable` |

---

## Design Decisions & Tradeoffs

* **Gateway Proxy vs. Forking Floci:** Intercepting AWS RDS at the HTTP/XML gateway keeps RAIOS decoupled from upstream Floci releases while backing RDS with real Kubernetes PostgreSQL PVCs (no Docker socket required).
* **Safe-by-Default Persistence:** `db delete`, `queue delete`, `ai disable`, `aws disable`, and `region destroy` preserve PVCs unless `--delete-data` is passed.
* **`Recreate` Deployment Strategy for Floci:** Floci's hybrid persistence uses an exclusive `.floci.lock` file on `/app/data`; `Recreate` guarantees zero lock contention across pod restarts.
* **Honest Compatibility Scope:** `raios aws services`, `raios gcp services`, and `raios azure services` list only verified scopes rather than claiming 100% cloud parity.
* **Lightweight ZTrust Posture Audit (`0–100`):** `raios ztrust audit` checks 6 live Kubernetes controls (Landing Zone Pod Security Standards `25`, default-deny NetworkPolicies `20`, ResourceQuotas/LimitRanges `15`, namespace-scoped RBAC `15`, zero privileged containers `15`, pinned image tags `10`). It is a zero-RAM posture check — not a full CIS Kubernetes Benchmark (`kube-bench`), Docker Hardened Images (DHI), or CVE scanner (Trivy).
* **Logical Snapshot Failover vs. Synchronous HA:** `raios fiber failover` uses architecture-independent logical SHA-256 snapshots (`pg_dump` + Redis RDB + JSON) so workloads move cleanly across `amd64 ↔ arm64` (~29.6s verified), rather than synchronous zero-RPO OLTP replication.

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
* **`v0.4.1`:** **`RAIOS Fiber`** (multi-laptop WireGuard/Tailscale/Headscale federation, `amd64 ↔ arm64` live failover, multi-region scaling, Global Caddy failover) + **Private OCI Container Registry** (`localhost:5000`) + **Custom VPCs & Landing Zones** (`+ Create VPC` & `--vpc` deploys) + **Lightweight RDS Performance Insights** (0 MiB RAM) + **Per-Pod CPU/RAM Share Bars** + **HPA Autoscaling**.
* **`v0.5.0` (Current):** **`RAIOS Lakehouse`** (in-process **DuckDB** querying Parquet/CSV/JSON directly from Silo S3 with `0 MiB` extra K8s RAM — AWS Athena / GCP BigQuery / Azure Synapse equivalent) + **MySQL / MariaDB 11.4** (`raios db create --engine mysql`) + **3-Cube Showcase Apps** (`synthetic-bank`, `plant-dna`, `space-lab`).

> The original Hyper-V VM runtime prototype is preserved under Git tag `archive/hyperv-runtime`.
