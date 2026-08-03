"""Tests for the R2Client against moto (S3 mock)."""

from __future__ import annotations

import os

import pytest

boto3 = pytest.importorskip("boto3")
moto = pytest.importorskip("moto")
from moto import mock_aws  # type: ignore[import-not-found]

from memory_mcp.config import Config
from memory_mcp.r2 import R2Client, R2Error


def _cfg(bucket: str = "test-bucket") -> Config:
    return Config(
        r2_account_id="acct",
        r2_access_key_id="ak",
        r2_secret_access_key="sk",
        r2_bucket=bucket,
        r2_endpoint="https://acct.r2.cloudflarestorage.com",
        r2_presign_ttl=60,
        # Mongo fields unused by R2Client, but Config requires them typed.
        mongodb_uri="",
    )


@mock_aws
def _seed_bucket(cfg: Config):
    # moto needs credentials in env; any non-empty values work.
    os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
    os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    s3 = boto3.client("s3", endpoint_url=cfg.r2_resolved_endpoint, region_name="us-east-1")
    s3.create_bucket(Bucket=cfg.r2_bucket)
    return s3


@mock_aws
def test_bucket_exists_false_then_true():
    cfg = _cfg()
    os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
    os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
    os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
    client = R2Client(cfg)
    assert client.bucket_exists() is False
    client.create_bucket()
    assert client.bucket_exists() is True


@mock_aws
def test_put_get_delete_roundtrip():
    cfg = _cfg()
    _seed_bucket(cfg)
    client = R2Client(cfg)
    etag, size = client.put_md("memories/abc.md", "# hello\nbody")
    assert size == len("# hello\nbody".encode("utf-8"))
    assert etag
    got = client.get_md("memories/abc.md")
    assert got == "# hello\nbody"
    head = client.head("memories/abc.md")
    assert head and head["bytes"] == size
    client.delete("memories/abc.md")
    assert client.head("memories/abc.md") is None


@mock_aws
def test_get_missing_raises():
    cfg = _cfg()
    _seed_bucket(cfg)
    client = R2Client(cfg)
    with pytest.raises(R2Error):
        client.get_md("memories/missing.md")


@mock_aws
def test_presign_returns_url():
    cfg = _cfg()
    _seed_bucket(cfg)
    client = R2Client(cfg)
    client.put_md("memories/x.md", "x")
    url = client.presign("memories/x.md")
    assert url.startswith("https://")
    assert "memories/x.md" in url


def test_public_url_none_without_base():
    cfg = _cfg()
    cfg.r2_public_base = ""
    client = R2Client(cfg)
    assert client.public_url("memories/x.md") is None


def test_public_url_with_base():
    cfg = _cfg()
    cfg.r2_public_base = "https://mem.example.com"
    client = R2Client(cfg)
    assert client.public_url("memories/x.md") == "https://mem.example.com/memories/x.md"


def test_unconfigured_raises():
    cfg = Config()  # nothing set
    with pytest.raises(R2Error):
        R2Client(cfg)
