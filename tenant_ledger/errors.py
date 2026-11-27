from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


class ApiError(HTTPException):
    def __init__(self, status_code: int, code: str, message: str,
                 reasons: list | None = None, extra: dict | None = None):
        super().__init__(status_code=status_code, detail=message)
        self.error_code = code
        self.reasons = reasons
        self.extra = extra


def not_found(message: str = "resource not found") -> ApiError:
    return ApiError(404, "NOT_FOUND", message)


def forbidden(message: str = "insufficient role for this operation") -> ApiError:
    return ApiError(403, "FORBIDDEN", message)


def bad_request(message: str, reasons: list | None = None) -> ApiError:
    return ApiError(400, "VALIDATION", message, reasons=reasons)


def conflict(message: str, extra: dict | None = None) -> ApiError:
    return ApiError(409, "DUPLICATE", message, extra=extra)


def error_body(code: str, message: str, reasons=None, extra=None) -> dict:
    body = {"code": code, "message": message}
    if reasons:
        body["reasons"] = reasons
    if extra:
        body.update(extra)
    return {"error": body}


def install_error_handlers(app) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_request, exc: ApiError):
        return JSONResponse(
            status_code=exc.status_code,
            content=error_body(exc.error_code, exc.detail, exc.reasons,
                               exc.extra))

    @app.exception_handler(RequestValidationError)
    async def _request_validation_error(_request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content=error_body(
                "VALIDATION", "request body is invalid",
                [{"code": "E_BAD_REQUEST",
                  "message": "; ".join(str(e["msg"]) for e in exc.errors())}]))
