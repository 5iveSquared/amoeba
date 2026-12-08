from __future__ import annotations

import hashlib
from dataclasses import dataclass

from google.cloud import storage as gcs


@dataclass(frozen=True)
class UploadResult:
    sha256: bytes
    size_bytes: int


class StorageService:
    def __init__(self, bucket_name: str, credentials_file: str | None = None) -> None:
        self.bucket_name = bucket_name
        self._credentials_file = credentials_file
        self._client: gcs.Client | None = None

    @property
    def _gcs(self) -> gcs.Client:
        if self._client is None:
            if self._credentials_file:
                self._client = gcs.Client.from_service_account_json(self._credentials_file)
            else:
                self._client = gcs.Client()
        return self._client

    def upload(
        self,
        object_key: str,
        data: bytes,
        content_type: str,
        original_filename: str | None = None,
    ) -> UploadResult:
        sha256 = hashlib.sha256(data).digest()
        blob = self._gcs.bucket(self.bucket_name).blob(object_key)
        metadata: dict[str, str] = {"sha256": sha256.hex()}
        if original_filename:
            metadata["original-filename"] = original_filename
        blob.metadata = metadata
        blob.upload_from_string(data, content_type=content_type)
        return UploadResult(sha256=sha256, size_bytes=len(data))

    def download(self, object_key: str) -> tuple[bytes, str]:
        blob = self._gcs.bucket(self.bucket_name).blob(object_key)
        data = blob.download_as_bytes()
        return data, blob.content_type or "application/octet-stream"
