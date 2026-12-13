"""FastAPI exception handlers mapping errors to SpaceTraders {"error": ...} format."""

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from forktraders.domain.errors import AppError, ErrorCode


async def app_error_handler(_request: Request, exc: AppError) -> JSONResponse:
    """Serialize AppError into SpaceTraders error envelope."""
    headers = getattr(exc, "headers", None)
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {
                "message": exc.message,
                "code": int(exc.code),
                "data": exc.data,
            }
        },
        headers=headers,
    )


async def validation_error_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
    """Serialize FastAPI RequestValidationError into SpaceTraders error envelope."""
    return JSONResponse(
        status_code=422,
        content={
            "error": {
                "message": "Request validation failed",
                "code": int(ErrorCode.VALIDATION_ERROR),
                "data": {"errors": jsonable_encoder(exc.errors())},
            }
        },
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Register SpaceTraders exception handlers on the FastAPI app."""
    app.add_exception_handler(AppError, app_error_handler)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, validation_error_handler)  # type: ignore[arg-type]
