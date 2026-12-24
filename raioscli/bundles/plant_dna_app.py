"""
RAIOS Life Sciences — Plant DNA Detective (Cube 2 Showcase App).

Deterministic, reproducible educational plant DNA sequence comparison service:
- Built-in synthetic plant FASTA samples (clearly labeled synthetic educational data)
- Strict input validation (A/T/C/G/N bases only; rejects invalid or empty sequences)
- Exact base-by-base alignment, similarity %, GC content, mismatch positions, and SHA-256 checksum
- Optional report archival to RAIOS Silo S3 (when S3_ENDPOINT is configured)
"""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field


S3_ENDPOINT = os.environ.get("S3_ENDPOINT", "")
REPORTS_BUCKET = os.environ.get("REPORTS_BUCKET", "statements")
RAIOS_REGION = os.environ.get("RAIOS_REGION", "ap-sg-1")
POD_NAME = os.environ.get("POD_NAME", platform.node() or "plant-dna")
TOOL_VERSION = "raios-plant-dna/0.4.1"

VALID_BASES = set("ATCGN")

# Clearly labeled synthetic educational plant chloroplast-style segments (60 bp)
SYNTHETIC_SAMPLES: dict[str, dict[str, str]] = {
    "arabidopsis": {
        "id": "arabidopsis",
        "name": "Arabidopsis thaliana (Thale Cress)",
        "tag": "Synthetic Educational Sample • 60 bp",
        "sequence": "ATGTCACCACAAACAGAGACTAAAGCAAGTGTTGGATTCAAAGCTGGTGTTAAAGATTAC",
    },
    "rice": {
        "id": "rice",
        "name": "Oryza sativa (Rice)",
        "tag": "Synthetic Educational Sample • 60 bp",
        "sequence": "ATGTCACCACAAACAGAAACTAAAGCAAGTGTTGGATTTAAAGCTGGTGTTAAGGATTAC",
    },
    "sunflower": {
        "id": "sunflower",
        "name": "Helianthus annuus (Sunflower)",
        "tag": "Synthetic Educational Sample • 60 bp",
        "sequence": "ATGTCACCACAAACAGAGACTAAAGCAGGTGTTGGATTCAAAGCTGGTGTTAAAGAGTAC",
    },
    "maize": {
        "id": "maize",
        "name": "Zea mays (Maize / Corn)",
        "tag": "Synthetic Educational Sample • 60 bp",
        "sequence": "ATGTCACCACAAACAGAAACTAAAGCAAGTGTTGGATTCAAAGCTGGAGTTAAGGATTAT",
    },
}


class CompareRequest(BaseModel):
    label_a: str = Field(default="Plant A", min_length=1, max_length=80)
    label_b: str = Field(default="Plant B", min_length=1, max_length=80)
    seq_a: str = Field(min_length=1, max_length=5000)
    seq_b: str = Field(min_length=1, max_length=5000)
    archive_s3: bool = False


def clean_fasta(raw: str) -> str:
    lines = [ln.strip() for ln in (raw or "").splitlines() if ln.strip() and not ln.strip().startswith(">")]
    seq = "".join(lines).replace(" ", "").upper()
    if not seq:
        raise ValueError("Sequence cannot be empty.")
    invalid = sorted({ch for ch in seq if ch not in VALID_BASES})
    if invalid:
        raise ValueError(f"Invalid DNA character(s): {', '.join(invalid)}. Allowed: A, T, C, G, N.")
    return seq


def compare_sequences(seq_a_raw: str, seq_b_raw: str, *, label_a: str = "Plant A", label_b: str = "Plant B") -> dict[str, Any]:
    seq_a = clean_fasta(seq_a_raw)
    seq_b = clean_fasta(seq_b_raw)
    compared_len = min(len(seq_a), len(seq_b))
    max_len = max(len(seq_a), len(seq_b))

    matches = 0
    differences: list[dict[str, Any]] = []
    alignment: list[dict[str, Any]] = []

    for idx in range(compared_len):
        a = seq_a[idx]
        b = seq_b[idx]
        is_match = a == b
        if is_match:
            matches += 1
        else:
            differences.append({"position": idx + 1, "base_a": a, "base_b": b})
        alignment.append({"pos": idx + 1, "a": a, "b": b, "match": is_match})

    similarity_pct = round((matches * 100.0) / compared_len, 2) if compared_len else 0.0
    gc_a = round((sum(1 for c in seq_a if c in "GC") * 100.0) / len(seq_a), 1)
    gc_b = round((sum(1 for c in seq_b if c in "GC") * 100.0) / len(seq_b), 1)

    digest_input = json.dumps(
        {"tool": TOOL_VERSION, "seq_a": seq_a, "seq_b": seq_b},
        sort_keys=True,
    ).encode("utf-8")
    checksum = hashlib.sha256(digest_input).hexdigest()

    return {
        "tool_version": TOOL_VERSION,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "label_a": label_a,
        "label_b": label_b,
        "length_a": len(seq_a),
        "length_b": len(seq_b),
        "length_mismatch": len(seq_a) != len(seq_b),
        "compared_positions": compared_len,
        "uncompared_tail": max_len - compared_len,
        "matching_positions": matches,
        "different_positions": len(differences),
        "similarity_pct": similarity_pct,
        "gc_content_a_pct": gc_a,
        "gc_content_b_pct": gc_b,
        "differences": differences,
        "alignment": alignment,
        "sha256": checksum,
        "note": (
            "Educational short-region base comparison only; "
            "do not equate a short segment with whole-genome relatedness."
        ),
    }


def _archive_report_to_s3(report: dict[str, Any]) -> str | None:
    if not S3_ENDPOINT:
        return None
    try:
        import boto3

        s3 = boto3.client(
            "s3",
            endpoint_url=S3_ENDPOINT,
            aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID", "raiosadmin"),
            aws_secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY", ""),
            region_name="us-east-1",
        )
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        key = f"plant-dna/report-{ts}-{report['sha256'][:10]}.json"
        s3.put_object(
            Bucket=REPORTS_BUCKET,
            Key=key,
            Body=json.dumps(report, indent=2).encode("utf-8"),
        )
        return f"s3://{REPORTS_BUCKET}/{key}"
    except Exception:
        return None


app = FastAPI(title="RAIOS Life Sciences — Plant DNA Detective", version="0.4.1")


def _load_ui() -> str:
    for p in (
        Path(__file__).resolve().parent / "index.html",
        Path(__file__).resolve().parent / "plant_dna_ui.html",
    ):
        if p.exists():
            return p.read_text(encoding="utf-8")
    return "<h1>RAIOS Plant DNA Detective</h1><p>Open <a href='/docs'>/docs</a></p>"


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def ui_root() -> HTMLResponse:
    return HTMLResponse(content=_load_ui())


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "plant-dna"}


@app.get("/ready")
def ready() -> dict[str, str]:
    return {"status": "ready", "service": "plant-dna"}


@app.get("/meta")
def meta() -> dict[str, str]:
    arch = platform.machine().lower()
    if arch in ("x86_64", "amd64"):
        arch = "amd64"
    elif arch in ("aarch64", "arm64"):
        arch = "arm64"
    return {"service": "plant-dna", "region": RAIOS_REGION, "arch": arch, "pod": POD_NAME}


@app.get("/samples")
def list_samples() -> list[dict[str, str]]:
    return list(SYNTHETIC_SAMPLES.values())


@app.post("/compare")
def compare_endpoint(req: CompareRequest) -> dict[str, Any]:
    try:
        report = compare_sequences(
            req.seq_a,
            req.seq_b,
            label_a=req.label_a,
            label_b=req.label_b,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if req.archive_s3:
        report["s3_uri"] = _archive_report_to_s3(report)
    return report
