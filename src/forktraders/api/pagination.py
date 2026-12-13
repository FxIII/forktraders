"""Pagination query parameters (`page`, `limit` 1..20) and `Meta` / `PaginatedResponse` builders."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, TypeVar

from fastapi import Depends, Query

from forktraders.schemas.common import Meta
from forktraders.schemas.envelopes import PaginatedResponse

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class PageParams:
    """Validated SpaceTraders pagination parameters (`page >= 1`, `1 <= limit <= 20`)."""

    page: int = 1
    limit: int = 10


def get_page_params(
    page: Annotated[int, Query(ge=1, description="What entry offset to request")] = 1,
    limit: Annotated[
        int, Query(ge=1, le=20, description="How many entries to return per page")
    ] = 10,
) -> PageParams:
    """FastAPI dependency extracting validated `page` and `limit` query parameters."""
    return PageParams(page=page, limit=limit)


PaginationDep = Annotated[PageParams, Depends(get_page_params)]


def build_meta(*, total: int, page: int, limit: int) -> Meta:
    """Construct a SpaceTraders `Meta` object."""
    return Meta(total=max(0, total), page=page, limit=limit)


def build_paginated_response(
    items: list[T],
    *,
    total: int,
    params: PageParams,
) -> PaginatedResponse[T]:
    """Wrap `items` and `Meta` into a `PaginatedResponse[T]`."""
    return PaginatedResponse[T](
        data=items,
        meta=build_meta(total=total, page=params.page, limit=params.limit),
    )
