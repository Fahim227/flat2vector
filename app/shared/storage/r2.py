from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from botocore.exceptions import ClientError

from app.shared.ports import ObjectDeleteFailed, ObjectNotFound, validate_prefix

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

_MISSING_CODES = {"NoSuchKey", "404", "NotFound"}


class R2Storage:
    """ObjectStorage and UrlSigner over the S3 API (Cloudflare R2, MinIO)."""

    def __init__(self, client: S3Client, bucket: str, signing_client: S3Client | None = None) -> None:
        self._client = client
        self._bucket = bucket
        # Signing is local (no network call): a client on the public endpoint makes links a browser can open.
        self._signing_client = signing_client or client

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        await asyncio.to_thread(
            self._client.put_object, Bucket=self._bucket, Key=key, Body=data, ContentType=content_type
        )

    async def get(self, key: str) -> bytes:
        try:
            return await asyncio.to_thread(self._get, key)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in _MISSING_CODES:
                raise ObjectNotFound(key) from exc
            raise

    def _get(self, key: str) -> bytes:
        response = self._client.get_object(Bucket=self._bucket, Key=key)
        return response["Body"].read()

    async def delete_prefix(self, prefix: str) -> int:
        validate_prefix(prefix)
        return await asyncio.to_thread(self._delete_prefix, prefix)

    def _delete_prefix(self, prefix: str) -> int:
        total = 0
        paginator = self._client.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=self._bucket, Prefix=prefix):
            contents = page.get("Contents")
            if not contents:
                continue
            response = self._client.delete_objects(
                Bucket=self._bucket,
                Delete={"Objects": [{"Key": item["Key"]} for item in contents], "Quiet": True},
            )
            errors = response.get("Errors")
            if errors:
                raise ObjectDeleteFailed(f"{len(errors)} objects not deleted under {prefix}")
            total += len(contents)
        return total

    def signed_url(self, key: str, ttl_seconds: int = 900, *, download_name: str | None = None) -> str:
        params = {"Bucket": self._bucket, "Key": key}
        if download_name is not None:
            params["ResponseContentDisposition"] = f'attachment; filename="{download_name}"'
        return self._signing_client.generate_presigned_url("get_object", Params=params, ExpiresIn=ttl_seconds)
