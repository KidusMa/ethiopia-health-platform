"""Prepare the lakehouse bucket: wait for the S3 endpoint, create the bucket, enable versioning.

Runs as the ``storage-init`` service in docker-compose (``ethhealth init-storage``), using the
platform's own image, so no extra container image has to be downloaded. Safe to run repeatedly.
"""

from __future__ import annotations

import time
from urllib.parse import urlparse

from ethhealth.config import Settings
from ethhealth.logging import get_logger

log = get_logger(__name__)


def bucket_name(lake_root: str) -> str:
    parsed = urlparse(lake_root)
    if parsed.scheme not in ("s3", "s3a") or not parsed.netloc:
        raise ValueError(f"lake root is not an s3:// URI: {lake_root!r}")
    return parsed.netloc


def init_storage(settings: Settings, *, attempts: int = 60, delay: float = 2.0) -> str:
    """Create the lake bucket if missing and turn on versioning. Returns the bucket name."""
    import boto3
    from botocore.config import Config
    from botocore.exceptions import BotoCoreError, ClientError

    bucket = bucket_name(settings.lake_root)
    s3 = boto3.client(
        "s3",
        endpoint_url=settings.s3_endpoint,
        region_name=settings.s3_region,
        aws_access_key_id=settings.s3_access_key.get_secret_value()
        if settings.s3_access_key
        else None,
        aws_secret_access_key=(
            settings.s3_secret_key.get_secret_value() if settings.s3_secret_key else None
        ),
        config=Config(s3={"addressing_style": "path"}, retries={"max_attempts": 3}),
    )

    for attempt in range(1, attempts + 1):
        try:
            s3.list_buckets()
            break
        except (BotoCoreError, ClientError) as exc:
            if isinstance(exc, ClientError) and exc.response["Error"]["Code"] in (
                "InvalidAccessKeyId",
                "SignatureDoesNotMatch",
                "AccessDenied",
            ):
                raise RuntimeError(
                    "object storage rejected the credentials; check ETHHEALTH_S3_ACCESS_KEY / "
                    "ETHHEALTH_S3_SECRET_KEY in .env"
                ) from exc
            log.info("storage.waiting", endpoint=settings.s3_endpoint, attempt=attempt)
            time.sleep(delay)
    else:
        raise RuntimeError(f"object storage at {settings.s3_endpoint} did not become ready")

    try:
        s3.head_bucket(Bucket=bucket)
        log.info("storage.bucket_exists", bucket=bucket)
    except ClientError:
        s3.create_bucket(Bucket=bucket)
        log.info("storage.bucket_created", bucket=bucket)

    s3.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
    log.info("storage.ready", bucket=bucket, versioning="Enabled")
    return bucket
