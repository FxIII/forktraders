"""Request bodies and response envelope schemas."""

from typing import Generic, TypeVar

from pydantic import BaseModel

from forktraders.schemas.common import Meta

T = TypeVar("T")


class ApiDataResponse(BaseModel, Generic[T]):
    data: T


class PaginatedResponse(BaseModel, Generic[T]):
    data: list[T]
    meta: Meta
