"""Cloudflare R2 client (S3-compatible via boto3).

R2 is the **content store**: every memory is a `.md` file at
`memories/{id}.md`. This module is a thin wrapper providing only what
the store needs: put/get/delete/head/presign, plus create_bucket.

One `R2Client` per process. Credentials come from `Config`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import List, Optional

import boto3
from botocore.client import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError

from .config import Config

log = logging.getLogger(__name__)

# R2 only supports a subset of S3; use path-style addressing and sigv4.
_BOTO_CONFIG = BotoConfig(
    signature_version="s3v4",
    s3={"addressing_style": "path"},
    retries={"max_attempts": 3, "mode": "standard"},
)


class R2Error(Exception):
    """Raised for R2/S3 errors after a thin wrap."""


class R2Conflict(R2Error):
    """Raised when a conditional object write no longer matches its ETag."""


@dataclass
class R2Diagnosis:
    """Structured result of R2Client.diagnose()."""

    endpoint: str
    bucket: str
    status: str = "unknown"  # ok | missing_bucket | auth | network | error | unknown
    hint: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def message(self) -> str:
        prefix = {
            "ok": "✓",
            "missing_bucket": "✗",
            "auth": "✗",
            "network": "✗",
            "error": "✗",
            "unknown": "?",
        }.get(self.status, "?")
        base = f"{prefix} R2 bucket '{self.bucket}' @ {self.endpoint}"
        if self.ok:
            return base + " — reachable"
        return base + f"\n    {self.hint}" if self.hint else base


class R2Client:
    """Thin Cloudflare R2 client backed by boto3."""

    def __init__(self, cfg: Config):
        if not cfg.is_r2_configured():
            raise R2Error(
                "R2 is not configured. Run `memory setup` or set R2_ACCOUNT_ID, "
                "R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY."
            )
        self._cfg = cfg
        self._bucket = cfg.r2_bucket
        self._s3 = boto3.client(
            "s3",
            endpoint_url=cfg.r2_resolved_endpoint,
            aws_access_key_id=cfg.r2_access_key_id,
            aws_secret_access_key=cfg.r2_secret_access_key,
            config=_BOTO_CONFIG,
            region_name="auto",  # R2 ignores region but boto3 requires one
        )

    # ── Bucket ───────────────────────────────────────────────────────
    def bucket_exists(self) -> bool:
        """Check bucket existence via ListObjectsV2 (not HeadBucket).

        R2 API tokens scoped to Object Read & Write are denied HeadBucket
        (which needs admin access), so we use ListObjectsV2 which only needs
        Object Read — the same approach as diagnose().
        """
        try:
            self._s3.list_objects_v2(Bucket=self._bucket, MaxKeys=0)
            return True
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("404", "NoSuchBucket"):
                return False
            raise R2Error(f"Could not check bucket {self._bucket}: {exc}") from exc
        except BotoCoreError as exc:
            raise R2Error(f"Network error checking bucket: {exc}") from exc

    def diagnose(self) -> R2Diagnosis:
        """Run a richer connectivity check, returning a structured result.

        Uses ListObjectsV2 (not HeadBucket) because R2 API tokens with only
        'Object Read & Write' permission — a very common, totally-valid config —
        are denied HeadBucket (which needs admin access). So HeadBucket would
        wrongly report a working token as 'auth failed'. ListObjectsV2 only
        needs Object Read, which every usable token has.

        Distinguishes OK / MISSING_BUCKET / AUTH / NETWORK / ERROR and includes
        the resolved endpoint + bucket so the user can verify the values.
        """
        d = R2Diagnosis(endpoint=self._cfg.r2_resolved_endpoint, bucket=self._bucket)
        try:
            # ListObjectsV2 with MaxKeys=0 just tests access without transferring.
            self._s3.list_objects_v2(Bucket=self._bucket, MaxKeys=0)
            d.status = "ok"
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            msg = exc.response.get("Error", {}).get("Message", str(exc))
            http = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", "")
            # R2/S3 signals a missing bucket via NoSuchBucket/404.
            if code in ("404", "NoSuchBucket", "NoSuchKey"):
                d.status = "missing_bucket"
                d.hint = (
                    f"Bucket '{self._bucket}' does not exist. Create it in the "
                    "Cloudflare R2 dashboard, or let setup create it."
                )
            elif (
                code in ("403", "Forbidden", "AccessDenied", "AllAccessDisabled")
                or http == 403
            ):
                # Disambiguate: a 403 here (on ListObjects, not HeadBucket) really
                # does mean the token can't read objects — a genuine auth/scope problem.
                d.status = "auth"
                d.hint = self._auth_hint(code, http)
            else:
                d.status = "error"
                d.hint = f"R2 returned {code} {http}: {msg}"
        except BotoCoreError as exc:
            d.status = "network"
            d.hint = (
                f"Could not reach R2 at {self._cfg.r2_resolved_endpoint}: {exc}. "
                "Check R2_ACCOUNT_ID / R2_ENDPOINT and your network."
            )
        return d

    def _auth_hint(self, code: str = "", http="") -> str:
        return (
            f"403 Forbidden (code={code or '?'}, http={http or '?'}) — the R2 API "
            "token cannot read objects in this bucket. Most likely:\n"
            "  • The token is missing 'Object Read & Write' permission, OR\n"
            "  • The token is scoped to a different bucket (not "
            f"'{self._cfg.r2_bucket}'), OR\n"
            "  • The Access Key ID / Secret don't match this account. "
            "Re-issue the token in Cloudflare → R2 → Manage R2 API Tokens with "
            "'Object Read & Write' and scope 'Apply to all buckets' (or this bucket)."
        )

    def create_bucket(self) -> None:
        try:
            self._s3.create_bucket(Bucket=self._bucket)
        except (ClientError, BotoCoreError) as exc:
            raise R2Error(f"Could not create bucket {self._bucket}: {exc}") from exc

    # ── Object CRUD ──────────────────────────────────────────────────
    def put_md(
        self,
        key: str,
        body: str,
        *,
        if_match: Optional[str] = None,
        if_none_match: Optional[str] = None,
    ) -> tuple[str, int]:
        """Upload a .md object, optionally guarded by an ETag condition."""
        data = body.encode("utf-8")
        request = {
            "Bucket": self._bucket,
            "Key": key,
            "Body": data,
            "ContentType": "text/markdown; charset=utf-8",
        }
        if if_match is not None:
            etag = if_match.strip('"')
            request["IfMatch"] = f'"{etag}"'
        if if_none_match is not None:
            request["IfNoneMatch"] = if_none_match
        try:
            resp = self._s3.put_object(**request)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            if code in ("PreconditionFailed", "412") or status == 412:
                raise R2Conflict(f"R2 object changed before conditional write: {key}") from exc
            raise R2Error(f"Could not write R2 object {key}: {exc}") from exc
        except BotoCoreError as exc:
            raise R2Error(f"Could not write R2 object {key}: {exc}") from exc
        etag = (resp.get("ETag") or "").strip('"')
        return etag, len(data)

    def get_md(self, key: str) -> str:
        """Download and return the object body as text."""
        try:
            resp = self._s3.get_object(Bucket=self._bucket, Key=key)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("404", "NoSuchKey"):
                raise R2Error(f"R2 object not found: {key}") from exc
            raise R2Error(f"Could not read R2 object {key}: {exc}") from exc
        except BotoCoreError as exc:
            raise R2Error(f"Network error reading {key}: {exc}") from exc
        return resp["Body"].read().decode("utf-8")

    def delete(self, key: str) -> None:
        try:
            self._s3.delete_object(Bucket=self._bucket, Key=key)
        except (ClientError, BotoCoreError) as exc:
            # Idempotent: a missing object on delete is not an error here.
            log.warning("R2 delete failed for %s: %s", key, exc)

    def head(self, key: str) -> Optional[dict]:
        """Return {etag, bytes, content_type} or None if the object is absent."""
        try:
            resp = self._s3.head_object(Bucket=self._bucket, Key=key)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("404", "NoSuchKey"):
                return None
            raise R2Error(f"Could not head R2 object {key}: {exc}") from exc
        return {
            "etag": (resp.get("ETag") or "").strip('"'),
            "bytes": resp.get("ContentLength"),
            "content_type": resp.get("ContentType"),
        }

    def list_md(self, prefix: str = "memories/") -> List[str]:
        """Return object keys under ``prefix`` (read-only listing)."""
        keys: List[str] = []
        try:
            paginator = self._s3.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self._bucket, Prefix=prefix):
                for obj in page.get("Contents") or []:
                    keys.append(obj["Key"])
        except (ClientError, BotoCoreError) as exc:
            raise R2Error(f"Could not list R2 objects: {exc}") from exc
        return keys

    # ── Sharing ──────────────────────────────────────────────────────
    def public_url(self, key: str) -> Optional[str]:
        """Return a public URL if R2_PUBLIC_BASE is set, else None."""
        base = self._cfg.r2_public_base
        if not base:
            return None
        return f"{base.rstrip('/')}/{key}"

    def presign(self, key: str, expires_in: Optional[int] = None) -> str:
        """Generate a presigned GET URL (default TTL from config)."""
        ttl = expires_in if expires_in is not None else self._cfg.r2_presign_ttl
        try:
            return self._s3.generate_presigned_url(
                "get_object",
                Params={"Bucket": self._bucket, "Key": key},
                ExpiresIn=ttl,
            )
        except (ClientError, BotoCoreError) as exc:
            raise R2Error(f"Could not presign {key}: {exc}") from exc
