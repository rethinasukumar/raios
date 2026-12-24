"""
RAIOS Space Lab — Moon Photo Explorer (Cube 3 Showcase App).

Deterministic local image-processing showcase:
- Built-in synthetic Moon photo sample + user upload (PNG/JPG/WEBP, max 8 MB)
- Transparent deterministic enhancements: Contrast, Sharpness, Denoise, Zoom/Crop
- Real measured before/after metrics (brightness, edge sharpness, SHA-256 hashes)
- Optional archival of original + processed images to RAIOS Silo S3
"""

import base64
from datetime import datetime, timezone
import hashlib
import io
import os
from pathlib import Path
import platform
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageOps, ImageStat


S3_ENDPOINT = os.environ.get("S3_ENDPOINT", "")
SPACE_BUCKET = os.environ.get("SPACE_BUCKET", "statements")
RAIOS_REGION = os.environ.get("RAIOS_REGION", "ap-sg-1")
POD_NAME = os.environ.get("POD_NAME", platform.node() or "space-lab")
MAX_UPLOAD_BYTES = 8 * 1024 * 1024


def generate_sample_moon_png() -> bytes:
    """Generate a clean synthetic lunar disc sample (no external assets or copyright issues)."""
    size = 480
    img = Image.new("RGB", (size, size), (8, 13, 26))
    draw = ImageDraw.Draw(img)

    # Subtle starfield
    for x, y, b in [
        (38, 52, 180), (92, 41, 130), (410, 66, 210), (442, 130, 150),
        (56, 390, 170), (112, 430, 140), (395, 412, 200), (438, 355, 160),
    ]:
        draw.ellipse((x, y, x + 2, y + 2), fill=(b, b, b + 15))

    # Moon disc
    cx, cy, r = 240, 240, 155
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(176, 180, 188))

    # Soft lunar maria (darker plains)
    maria = [
        (170, 155, 255, 225, (128, 133, 142)),
        (235, 145, 325, 215, (134, 138, 148)),
        (150, 215, 230, 290, (136, 140, 150)),
        (245, 230, 335, 305, (140, 145, 154)),
    ]
    for x0, y0, x1, y1, col in maria:
        draw.ellipse((x0, y0, x1, y1), fill=col)

    # Craters with subtle highlight rims
    craters = [
        (205, 195, 22), (290, 265, 28), (185, 295, 16), (275, 175, 14),
        (238, 328, 19), (322, 225, 13), (155, 250, 11), (242, 235, 10),
    ]
    for x, y, cr in craters:
        draw.ellipse((x - cr, y - cr, x + cr, y + cr), fill=(118, 122, 130), outline=(210, 214, 222), width=2)

    img = img.filter(ImageFilter.GaussianBlur(radius=1.4))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def measure_image(img: Image.Image) -> dict[str, Any]:
    gray = img.convert("L")
    mean_luma = round(float(ImageStat.Stat(gray).mean[0]), 2)
    edges = gray.filter(ImageFilter.FIND_EDGES)
    sharpness_score = round(float(ImageStat.Stat(edges).stddev[0]), 2)
    return {
        "width": img.width,
        "height": img.height,
        "brightness": mean_luma,
        "sharpness_score": sharpness_score,
    }


def enhance_moon_image(
    raw_bytes: bytes,
    *,
    contrast: float = 1.45,
    sharpness: float = 2.0,
    denoise: bool = True,
    zoom: float = 1.0,
) -> dict[str, Any]:
    try:
        orig = Image.open(io.BytesIO(raw_bytes)).convert("RGB")
    except Exception as exc:
        raise ValueError("Unsupported or corrupted image file. Use PNG, JPG, or WEBP.") from exc

    orig.thumbnail((960, 960), Image.Resampling.LANCZOS)
    orig_buf = io.BytesIO()
    orig.save(orig_buf, format="PNG")
    orig_png = orig_buf.getvalue()
    before_metrics = measure_image(orig)

    proc = orig.copy()
    steps: list[str] = []

    zoom = max(1.0, min(float(zoom), 2.2))
    if zoom > 1.01:
        nw = int(proc.width / zoom)
        nh = int(proc.height / zoom)
        left = (proc.width - nw) // 2
        top = (proc.height - nh) // 2
        proc = proc.crop((left, top, left + nw, top + nh)).resize(orig.size, Image.Resampling.LANCZOS)
        steps.append(f"center-crop {zoom:.2f}x")

    if denoise:
        proc = proc.filter(ImageFilter.MedianFilter(size=3))
        steps.append("median-denoise(3x3)")

    contrast = max(0.5, min(float(contrast), 3.0))
    proc = ImageEnhance.Contrast(proc).enhance(contrast)
    steps.append(f"contrast({contrast:.2f}x)")

    sharpness = max(0.5, min(float(sharpness), 3.5))
    proc = proc.filter(ImageFilter.UnsharpMask(radius=1.6, percent=int(sharpness * 75), threshold=2))
    proc = ImageEnhance.Sharpness(proc).enhance(sharpness)
    steps.append(f"unsharp+sharpness({sharpness:.2f}x)")

    out_buf = io.BytesIO()
    proc.save(out_buf, format="PNG")
    proc_png = out_buf.getvalue()
    after_metrics = measure_image(proc)

    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "steps": steps,
        "before": before_metrics,
        "after": after_metrics,
        "orig_sha256": hashlib.sha256(orig_png).hexdigest(),
        "enhanced_sha256": hashlib.sha256(proc_png).hexdigest(),
        "orig_b64": base64.b64encode(orig_png).decode("ascii"),
        "enhanced_b64": base64.b64encode(proc_png).decode("ascii"),
        "disclaimer": (
            "Transparent deterministic image processing only: enhancement clarifies existing "
            "contrast/edges and does not invent unseen lunar detail or prove photo authenticity."
        ),
    }


def _archive_to_s3(orig_png: bytes, enhanced_png: bytes, sha_prefix: str) -> str | None:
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
        key = f"space-lab/moon-{ts}-{sha_prefix[:8]}-enhanced.png"
        s3.put_object(Bucket=SPACE_BUCKET, Key=key, Body=enhanced_png, ContentType="image/png")
        return f"s3://{SPACE_BUCKET}/{key}"
    except Exception:
        return None


app = FastAPI(title="RAIOS Space Lab — Moon Photo Explorer", version="0.4.1")


def _load_ui() -> str:
    for p in (
        Path(__file__).resolve().parent / "index.html",
        Path(__file__).resolve().parent / "space_lab_ui.html",
    ):
        if p.exists():
            return p.read_text(encoding="utf-8")
    return "<h1>RAIOS Space Lab</h1><p>Open <a href='/docs'>/docs</a></p>"


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def ui_root() -> HTMLResponse:
    return HTMLResponse(content=_load_ui())


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "space-lab"}


@app.get("/ready")
def ready() -> dict[str, str]:
    return {"status": "ready", "service": "space-lab"}


@app.get("/meta")
def meta() -> dict[str, str]:
    arch = platform.machine().lower()
    if arch in ("x86_64", "amd64"):
        arch = "amd64"
    elif arch in ("aarch64", "arm64"):
        arch = "arm64"
    return {"service": "space-lab", "region": RAIOS_REGION, "arch": arch, "pod": POD_NAME}


class ProcessRequest(BaseModel):
    image_b64: str | None = None
    filename: str | None = None
    contrast: float = 1.45
    sharpness: float = 2.0
    denoise: bool = True
    zoom: float = 1.0
    archive_s3: bool = False


@app.post("/process")
def process_image(req: ProcessRequest) -> dict[str, Any]:
    if req.image_b64:
        b64_payload = req.image_b64.split(",", 1)[-1]
        try:
            raw = base64.b64decode(b64_payload)
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid base64 image payload.") from exc
        if len(raw) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Image exceeds 8 MB limit.")
        source_label = req.filename or "uploaded image"
    else:
        raw = generate_sample_moon_png()
        source_label = "built-in synthetic Moon sample"

    try:
        result = enhance_moon_image(
            raw,
            contrast=req.contrast,
            sharpness=req.sharpness,
            denoise=req.denoise,
            zoom=req.zoom,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    result["source"] = source_label
    if req.archive_s3:
        orig_bytes = base64.b64decode(result["orig_b64"])
        enh_bytes = base64.b64decode(result["enhanced_b64"])
        result["s3_uri"] = _archive_to_s3(orig_bytes, enh_bytes, result["enhanced_sha256"])
    return result
