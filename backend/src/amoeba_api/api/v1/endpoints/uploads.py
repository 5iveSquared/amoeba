"""File upload, serving, and document-link management."""
from __future__ import annotations

import uuid
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from amoeba_api.api.dependencies import BusinessAccess, get_tenant_business_access
from amoeba_api.auth.claims import Principal
from amoeba_api.auth.dependencies import get_principal
from amoeba_api.core.errors import ApplicationError
from amoeba_api.db.dependencies import get_session
from amoeba_api.schemas.common import DataResponse
from amoeba_api.services.storage import StorageService

router = APIRouter()

ALLOWED_CONTENT_TYPES = {
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/gif",
    "image/svg+xml",
    "application/pdf",
    "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "text/plain",
    "text/csv",
}
MAX_BYTES = 20 * 1024 * 1024  # 20 MB


class FileObjectRead(BaseModel):
    id: UUID
    original_filename: str | None
    content_type: str
    size_bytes: int
    file_url: str
    public_url: str | None = None


class ProductImageRead(BaseModel):
    id: UUID
    file_object_id: UUID
    relationship: str
    original_filename: str | None
    content_type: str
    size_bytes: int
    file_url: str
    public_url: str | None = None


def _get_storage(request: Request) -> StorageService:
    return request.app.state.storage


def _file_url(business_id: UUID, file_object_id: UUID) -> str:
    return f"/v1/businesses/{business_id}/files/{file_object_id}"


def _public_url(file_object_id: UUID, content_type: str) -> str | None:
    if content_type.startswith("image/"):
        return f"/v1/public/images/{file_object_id}"
    return None


@router.post(
    "/businesses/{business_id}/uploads",
    response_model=DataResponse[FileObjectRead],
    tags=["uploads"],
)
async def upload_file(
    file: Annotated[UploadFile, File()],
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    principal: Annotated[Principal, Depends(get_principal)],
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: Annotated[StorageService, Depends(_get_storage)],
) -> DataResponse[FileObjectRead]:
    if not storage.bucket_name:
        raise ApplicationError(
            status_code=503,
            problem_type="storage-not-configured",
            title="Storage not configured",
            detail="File storage is not configured for this environment.",
        )
    content_type = file.content_type or "application/octet-stream"
    if content_type not in ALLOWED_CONTENT_TYPES:
        raise ApplicationError(
            status_code=422,
            problem_type="unsupported-file-type",
            title="Unsupported file type",
            detail=f"Files of type {content_type!r} are not accepted. Upload images, PDFs, or Office documents.",
        )
    data = await file.read()
    if len(data) > MAX_BYTES:
        raise ApplicationError(
            status_code=422,
            problem_type="file-too-large",
            title="File too large",
            detail=f"Files must be under {MAX_BYTES // 1024 // 1024} MB.",
        )
    file_object_id = uuid.uuid4()
    safe_filename = (file.filename or "upload").replace("/", "_").replace("\\", "_")
    object_key = f"uploads/{access.business.id}/{file_object_id}/{safe_filename}"

    result = storage.upload(
        object_key=object_key,
        data=data,
        content_type=content_type,
        original_filename=file.filename,
    )

    row = (await session.execute(
        text("""
            INSERT INTO amoeba.file_objects (
                id, business_id, gcs_bucket, gcs_object_key,
                original_filename, content_type, size_bytes, sha256,
                malware_scan_status, uploaded_by_user_id
            ) VALUES (
                :id, :business_id, :bucket, :object_key,
                :original_filename, :content_type, :size_bytes, :sha256,
                'clean', :user_id
            )
            ON CONFLICT (business_id, sha256) WHERE archived_at IS NULL
            DO UPDATE SET original_filename = EXCLUDED.original_filename
            RETURNING id, original_filename, content_type, size_bytes
        """),
        {
            "id": file_object_id,
            "business_id": access.business.id,
            "bucket": storage.bucket_name,
            "object_key": object_key,
            "original_filename": file.filename,
            "content_type": content_type,
            "size_bytes": result.size_bytes,
            "sha256": result.sha256,
            "user_id": principal.profile_id,
        },
    )).mappings().one()
    await session.commit()

    return DataResponse(
        data=FileObjectRead(
            id=row["id"],
            original_filename=row["original_filename"],
            content_type=row["content_type"],
            size_bytes=row["size_bytes"],
            file_url=_file_url(access.business.id, row["id"]),
            public_url=_public_url(row["id"], row["content_type"]),
        )
    )


@router.get(
    "/businesses/{business_id}/files/{file_object_id}",
    tags=["uploads"],
)
async def download_file(
    file_object_id: UUID,
    access: Annotated[BusinessAccess, Depends(get_tenant_business_access)],
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: Annotated[StorageService, Depends(_get_storage)],
) -> Response:
    row = (
        await session.execute(
            text("""
                SELECT gcs_object_key, content_type, original_filename
                FROM amoeba.file_objects
                WHERE id = :id AND business_id = :business_id AND archived_at IS NULL
            """),
            {"id": file_object_id, "business_id": access.business.id},
        )
    ).mappings().one_or_none()
    if row is None:
        raise ApplicationError(
            status_code=404,
            problem_type="file-not-found",
            title="File not found",
            detail="The file does not exist or is not accessible in this workspace.",
        )
    data, content_type = storage.download(row["gcs_object_key"])
    filename = row["original_filename"] or "download"
    return Response(
        content=data,
        media_type=content_type,
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )


@router.get(
    "/public/images/{file_object_id}",
    tags=["uploads"],
    include_in_schema=False,
)
async def get_public_image(
    file_object_id: UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
    storage: Annotated[StorageService, Depends(_get_storage)],
) -> Response:
    """Unauthenticated image serving for product images embedded on external websites."""
    row = (
        await session.execute(
            text("""
                SELECT gcs_object_key, content_type, original_filename
                FROM amoeba.file_objects
                WHERE id = :id AND archived_at IS NULL
                  AND content_type LIKE 'image/%'
            """),
            {"id": file_object_id},
        )
    ).mappings().one_or_none()
    if row is None:
        raise ApplicationError(
            status_code=404,
            problem_type="image-not-found",
            title="Image not found",
            detail="The image does not exist.",
        )
    data, content_type = storage.download(row["gcs_object_key"])
    return Response(
        content=data,
        media_type=content_type,
        headers={
            "Cache-Control": "public, max-age=86400",
            "Access-Control-Allow-Origin": "*",
        },
    )
