"""Object storage abstraction: S3-compatible (R2/S3/Supabase) with local disk fallback."""
import logging
import re
from functools import lru_cache
from pathlib import Path

from app.db import settings

log = logging.getLogger("storage")


def _safe_filename(filename: str) -> str:
    clean = Path(filename or "file").name
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", clean).strip("._")
    return clean[:120] or "file"


def build_storage_key(workspace_id: str, doc_id: str, filename: str) -> str:
    return f"{workspace_id}/{doc_id}/{_safe_filename(filename)}"


@lru_cache(maxsize=1)
def _s3_client():
    import boto3

    kwargs = {
        "region_name": settings.s3_region or "auto",
        "aws_access_key_id": settings.s3_access_key_id or None,
        "aws_secret_access_key": settings.s3_secret_access_key or None,
    }
    if settings.s3_endpoint_url:
        kwargs["endpoint_url"] = settings.s3_endpoint_url
    return boto3.client("s3", **kwargs)


def _local_path(key: str) -> Path:
    root = Path(settings.local_storage_dir).resolve()
    target = (root / key).resolve()
    if not target.is_relative_to(root):
        raise ValueError("Invalid storage key")
    return target


def save_file(key: str, data: bytes, content_type: str | None = None) -> None:
    if settings.s3_bucket:
        _s3_client().put_object(
            Bucket=settings.s3_bucket,
            Key=key,
            Body=data,
            ContentType=content_type or "application/octet-stream",
        )
        return

    path = _local_path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def read_file(key: str) -> bytes | None:
    if settings.s3_bucket:
        try:
            obj = _s3_client().get_object(Bucket=settings.s3_bucket, Key=key)
            return obj["Body"].read()
        except Exception:  # noqa: BLE001
            log.warning("Could not read S3 object: %s", key)
            return None

    path = _local_path(key)
    if not path.is_file():
        return None
    return path.read_bytes()


def delete_file(key: str | None) -> None:
    if not key:
        return
    if settings.s3_bucket:
        try:
            _s3_client().delete_object(Bucket=settings.s3_bucket, Key=key)
        except Exception:  # noqa: BLE001
            log.warning("Could not delete S3 object: %s", key)
        return

    try:
        path = _local_path(key)
        if path.is_file():
            path.unlink()
    except Exception:  # noqa: BLE001
        log.warning("Could not delete local file: %s", key)