from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict


DataT = TypeVar("DataT")


class ResponseMetadata(BaseModel):
    request_id: str | None = None
    next_cursor: str | None = None


class DataResponse(BaseModel, Generic[DataT]):
    data: DataT
    meta: ResponseMetadata | None = None


class ProblemDetail(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: str
    title: str
    status: int
    detail: str
    request_id: str
    errors: list[dict[str, Any]] | None = None
