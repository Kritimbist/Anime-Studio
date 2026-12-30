from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path
from typing import Protocol


class ObjectStore(Protocol):
    def download_file(self, s3_key: str, dest: Path) -> None: ...
    def upload_file(self, src: Path, s3_key: str, content_type: str) -> None: ...


class LocalFsObjectStore:
    """Path-traversal-safe local disk ObjectStore fallback for dev and tests."""

    def __init__(
        self,
        root: Path,
        *,
        bucket: str = "anime-studio",
        public_base_url: str | None = None,
    ) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.bucket = bucket
        self.public_base_url = public_base_url.rstrip("/") if public_base_url else None

    def _resolve(self, s3_key: str) -> Path:
        clean = s3_key.lstrip("/")
        target = (self.root / clean).resolve()
        if target != self.root and self.root not in target.parents:
            raise ValueError(f"Invalid object key (escapes storage root): {s3_key}")
        return target

    def presign_get_url(self, s3_key: str, expires_in: int = 3600) -> str:
        _ = expires_in
        if self.public_base_url:
            return f"{self.public_base_url}/{s3_key.lstrip('/')}"
        return self._resolve(s3_key).as_uri()

    def upload_bytes(self, data: bytes, s3_key: str, content_type: str) -> str:
        _ = content_type
        digest = hashlib.sha256(data).hexdigest()
        dst = self._resolve(s3_key)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
        return digest

    def download_file(self, s3_key: str, dest: Path) -> None:
        src = self._resolve(s3_key)
        if not src.exists():
            raise FileNotFoundError(f"Object not found in local store: {s3_key}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)

    def upload_file(self, src: Path, s3_key: str, content_type: str) -> str:
        _ = content_type
        h = hashlib.sha256()
        with src.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        dst = self._resolve(s3_key)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        return h.hexdigest()


class S3AssetClient:
    """S3 / MinIO client with a dedicated public presign client to preserve SigV4 signatures."""

    def __init__(
        self,
        *,
        bucket: str,
        endpoint_url: str,
        access_key: str,
        secret_key: str,
        region: str = "us-east-1",
        public_endpoint_url: str | None = None,
    ) -> None:
        import boto3
        from botocore.client import Config as BotoConfig

        self.bucket = bucket
        s3_cfg = BotoConfig(signature_version="s3v4", s3={"addressing_style": "path"})
        self._client = boto3.client(
            "s3",
            endpoint_url=endpoint_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region,
            config=s3_cfg,
        )
        # Separate client avoids mutating Host header after SigV4 signing.
        sign_url = public_endpoint_url.rstrip("/") if public_endpoint_url else endpoint_url
        self._presign_client = boto3.client(
            "s3",
            endpoint_url=sign_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region,
            config=s3_cfg,
        )

    @classmethod
    def from_env(cls) -> S3AssetClient:
        return cls(
            bucket=os.environ["S3_BUCKET"],
            endpoint_url=os.environ["S3_ENDPOINT_URL"],
            access_key=os.environ["S3_ACCESS_KEY"],
            secret_key=os.environ["S3_SECRET_KEY"],
            region=os.getenv("S3_REGION", "us-east-1"),
            public_endpoint_url=os.getenv("S3_PUBLIC_ENDPOINT_URL") or None,
        )

    def presign_get_url(self, s3_key: str, expires_in: int = 3600) -> str:
        return self._presign_client.generate_presigned_url(
            ClientMethod="get_object",
            Params={"Bucket": self.bucket, "Key": s3_key},
            ExpiresIn=expires_in,
        )

    def upload_bytes(self, data: bytes, s3_key: str, content_type: str) -> str:
        digest = hashlib.sha256(data).hexdigest()
        self._client.put_object(
            Bucket=self.bucket,
            Key=s3_key,
            Body=data,
            ContentType=content_type,
            Metadata={"sha256": digest},
        )
        return digest

    def upload_file(self, src: Path, s3_key: str, content_type: str) -> str:
        h = hashlib.sha256()
        with src.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        digest = h.hexdigest()
        self._client.upload_file(
            str(src),
            self.bucket,
            s3_key,
            ExtraArgs={"ContentType": content_type, "Metadata": {"sha256": digest}},
        )
        return digest

    def download_file(self, s3_key: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        self._client.download_file(self.bucket, s3_key, str(dest))


class S3MinioObjectStore(S3AssetClient):
    """Backward-compatible alias for S3AssetClient."""
