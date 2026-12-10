"""The active Compose images use immutable digests."""
import re
from pathlib import Path


ROOT = Path(__file__).parents[2]
IMAGE = re.compile(r"^\s*image:\s*(\S+)\s*$", re.M)
DIGEST = re.compile(r"^[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}$")


def test_compose_images_are_pinned_by_digest():
    images = IMAGE.findall((ROOT / "compose.yaml").read_text("utf-8"))
    assert images
    assert all(DIGEST.fullmatch(image) for image in images)
