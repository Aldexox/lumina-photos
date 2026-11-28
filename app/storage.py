import io
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import boto3
from botocore.config import Config as BotoConfig

from .config import (
    LOCAL_STORAGE_DIR,
    SYSTEM_S3_ACCESS_KEY,
    SYSTEM_S3_BUCKET,
    SYSTEM_S3_ENDPOINT,
    SYSTEM_S3_REGION,
    SYSTEM_S3_SECRET_KEY,
)
from .db import db_cursor


@dataclass
class StorageTarget:
    backend: str  # "s3" or "local"
    provider_name: str
    endpoint_url: str = ""
    bucket: str = ""
    region: str = "auto"
    access_key_id: str = ""
    secret_access_key: str = ""


def resolve_storage_target(user_id: str) -> StorageTarget:
    """Resolve user-configured cloud S3 first, then system S3, then local fallback."""
    with db_cursor() as cur:
        cur.execute(
            "SELECT provider_name, endpoint_url, bucket, region, access_key_id, secret_access_key "
            "FROM cloud_configs WHERE user_id = ?",
            (user_id,),
        )
        row = cur.fetchone()
    if row:
        return StorageTarget(
            backend="s3",
            provider_name=row["provider_name"],
            endpoint_url=row["endpoint_url"],
            bucket=row["bucket"],
            region=row["region"] or "auto",
            access_key_id=row["access_key_id"],
            secret_access_key=row["secret_access_key"],
        )

    if SYSTEM_S3_BUCKET and SYSTEM_S3_ACCESS_KEY and SYSTEM_S3_SECRET_KEY:
        return StorageTarget(
            backend="s3",
            provider_name="System Cloud S3",
            endpoint_url=SYSTEM_S3_ENDPOINT,
            bucket=SYSTEM_S3_BUCKET,
            region=SYSTEM_S3_REGION,
            access_key_id=SYSTEM_S3_ACCESS_KEY,
            secret_access_key=SYSTEM_S3_SECRET_KEY,
        )

    LOCAL_STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    return StorageTarget(backend="local", provider_name="Local Sandbox (Fallback)")


def _make_s3_client(target: StorageTarget):
    kwargs = {
        "aws_access_key_id": target.access_key_id,
        "aws_secret_access_key": target.secret_access_key,
        "region_name": target.region or "auto",
        "config": BotoConfig(signature_version="s3v4"),
    }
    if target.endpoint_url:
        kwargs["endpoint_url"] = target.endpoint_url
    return boto3.client("s3", **kwargs)


def upload_bytes(target: StorageTarget, key: str, data: bytes, content_type: str) -> None:
    if target.backend == "s3":
        client = _make_s3_client(target)
        client.upload_fileobj(
            io.BytesIO(data),
            target.bucket,
            key,
            ExtraArgs={"ContentType": content_type},
        )
        return

    dest = LOCAL_STORAGE_DIR / key
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)


def upload_stream(target: StorageTarget, key: str, file_obj, content_type: str) -> None:
    """Stream directly to cloud storage without writing to local disk when using S3."""
    if target.backend == "s3":
        client = _make_s3_client(target)
        client.upload_fileobj(
            file_obj,
            target.bucket,
            key,
            ExtraArgs={"ContentType": content_type},
        )
        return

    dest = LOCAL_STORAGE_DIR / key
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "wb") as out:
        while True:
            chunk = file_obj.read(1024 * 1024)
            if not chunk:
                break
            out.write(chunk)


def delete_object(target: StorageTarget, key: Optional[str]) -> None:
    if not key:
        return
    if target.backend == "s3":
        client = _make_s3_client(target)
        client.delete_object(Bucket=target.bucket, Key=key)
        return

    path = LOCAL_STORAGE_DIR / key
    if path.exists():
        path.unlink()


def get_presigned_get_url(target: StorageTarget, key: str, expires_in: int = 300) -> Optional[str]:
    if target.backend != "s3":
        return None
    client = _make_s3_client(target)
    return client.generate_presigned_url(
        "get_object",
        Params={"Bucket": target.bucket, "Key": key},
        ExpiresIn=expires_in,
    )


def get_local_path(key: str) -> Path:
    return LOCAL_STORAGE_DIR / key


def test_s3_connection(target: StorageTarget) -> None:
    client = _make_s3_client(target)
    client.head_bucket(Bucket=target.bucket)
