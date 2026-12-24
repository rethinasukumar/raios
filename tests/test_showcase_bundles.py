import pytest
import yaml

from raioscli.bundles.plant_dna_app import compare_sequences
from raioscli.bundles.space_lab_app import enhance_moon_image, generate_sample_moon_png
from raioscli.control.showcase_bundles import (
    PLANT_DNA_NAME,
    SPACE_LAB_NAME,
    build_showcase_manifests,
)


def test_plant_dna_compare_sequences_and_validation():
    res = compare_sequences("ATGCGA", "ATGCTA", label_a="Plant A", label_b="Plant B")
    assert res["compared_positions"] == 6
    assert res["matching_positions"] == 5
    assert res["different_positions"] == 1
    assert res["similarity_pct"] == 83.33
    assert res["differences"] == [{"position": 5, "base_a": "G", "base_b": "T"}]
    assert len(res["sha256"]) == 64

    # Unequal lengths handled gracefully
    uneq = compare_sequences("ATGC", "ATGCTT")
    assert uneq["length_mismatch"] is True
    assert uneq["compared_positions"] == 4
    assert uneq["uncompared_tail"] == 2

    # Invalid DNA letters rejected
    with pytest.raises(ValueError, match="Invalid DNA"):
        compare_sequences("ATGX", "ATGC")


def test_space_lab_moon_image_enhancement():
    sample = generate_sample_moon_png()
    assert len(sample) > 1000

    out = enhance_moon_image(sample, contrast=1.5, sharpness=2.0, denoise=True, zoom=1.2)
    assert out["before"]["width"] == 480
    assert out["after"]["width"] == 480
    assert out["after"]["sharpness_score"] > 0
    assert "center-crop 1.20x" in out["steps"]
    assert len(out["orig_sha256"]) == 64
    assert len(out["enhanced_sha256"]) == 64

    with pytest.raises(ValueError, match="Unsupported"):
        enhance_moon_image(b"not-an-image")


def test_build_showcase_manifests_for_both_cubes():
    for name in (PLANT_DNA_NAME, SPACE_LAB_NAME):
        raw = build_showcase_manifests(name, workloads_namespace="raios-workloads", region_name="ap-sg-1")
        docs = list(yaml.safe_load_all(raw))
        assert [d["kind"] for d in docs] == ["ConfigMap", "Service", "Deployment"]
        cm, svc, dep = docs
        assert "FastAPI" in cm["data"]["app.py"]
        assert "<html" in cm["data"]["index.html"]
        assert svc["metadata"]["name"] == name
        container = dep["spec"]["template"]["spec"]["containers"][0]
        assert container["envFrom"][0]["secretRef"]["optional"] is True
