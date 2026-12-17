"""SUS-11/13/14: static checks of the service topology (real containers: CI job)."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
yaml = pytest.importorskip("yaml")


@pytest.fixture(scope="module")
def compose():
    text = (ROOT / "compose.yaml").read_text("utf-8")
    return yaml.safe_load(text)


def nets(compose, service):
    return set(compose["services"][service].get("networks", []))


def test_application_cannot_reach_ollama_or_the_internet_except_edge(compose):
    assert "inference_back" not in nets(compose, "app") | nets(compose, "index-docs")
    assert nets(compose, "ollama") == {"inference_back", "egress"}
    assert nets(compose, "model-gateway") == {"inference_front", "inference_back"}
    assert not nets(compose, "ollama") & {"db", "inference_front", "edge"}
    for name in ("db", "inference_front", "inference_back"):
        assert compose["networks"][name]["internal"] is True


def test_only_the_app_is_published_and_on_a_configured_address(compose):
    published = {name: svc["ports"] for name, svc in compose["services"].items() if svc.get("ports")}
    assert list(published) == ["app"]
    assert published["app"] == ["${SUS_BIND_ADDRESS:-127.0.0.1}:8501:8501"]
    env = compose["services"]["app"]["environment"]
    assert env["SUS_BIND_ADDRESS"] == "${SUS_BIND_ADDRESS:-127.0.0.1}" and env["SUS_ACCESS_MODE"].startswith("${")


@pytest.mark.parametrize("service", ["app", "migrate", "index-docs", "ingest-csv", "acquire", "purge", "model-gateway"])
def test_application_containers_are_unprivileged(compose, service):
    svc = compose["services"][service]
    assert svc["read_only"] is True and svc["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in svc["security_opt"] and not svc["user"].startswith("0")


def test_resource_limits(compose):
    for service in ("app", "ingest-csv", "model-gateway"):
        svc = compose["services"][service]
        assert svc.get("mem_limit") and svc.get("cpus")


def test_every_service_has_memory_cpu_and_process_limits(compose):
    # One runaway service (a model load, a fork loop, a huge query) must not take the host.
    for name, svc in compose["services"].items():
        assert svc.get("mem_limit") and svc.get("cpus") and svc.get("pids_limit"), name


def test_download_and_import_are_separated(compose):
    # The downloader reaches the internet and nothing else; the importer reaches the database only.
    acquire, ingest = compose["services"]["acquire"], compose["services"]["ingest-csv"]
    assert nets(compose, "acquire") == {"egress"} and "egress" not in nets(compose, "ingest-csv")
    assert not any("POSTGRES" in key for key in acquire.get("environment", {}))
    assert any(volume.endswith(":/data/raw:ro") for volume in ingest["volumes"])
