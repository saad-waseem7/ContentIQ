from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

from app.routers import content, health, ingest, insights, predict, recommend

MAX_BODY_BYTES = 1024 * 1024


class LimitBody:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http" or scope["method"] != "POST":
            return await self.app(scope, receive, send)

        # Count actual bytes, including requests without a Content-Length header.
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if len(body) + len(message["body"]) > MAX_BODY_BYTES:
                response = JSONResponse({"detail": "Request body too large"}, status_code=413)
                return await response(scope, receive, send)
            body.extend(message["body"])
            if not message.get("more_body"):
                break

        delivered = False

        async def replay():
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)


app = FastAPI(title="ContentIQ API")


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError):
    # Raw input can include non-finite floats or invalid UTF-8.
    errors = [{key: error[key] for key in ("loc", "msg", "type")} for error in exc.errors()]
    return JSONResponse({"detail": errors}, status_code=422)


# Browsers can send simple cross-origin POSTs without a CORS preflight.
UI_ORIGIN = "http://localhost:3000"


@app.middleware("http")
async def check_write_origin(request: Request, call_next):
    origin = request.headers.get("origin")
    if request.method == "POST" and origin is not None and origin not in {
        UI_ORIGIN, "http://localhost:8000", "http://127.0.0.1:8000",
    }:
        return JSONResponse({"detail": "Untrusted request origin"}, status_code=403)
    return await call_next(request)


app.add_middleware(LimitBody)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[UI_ORIGIN],
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)

# Reject foreign Host headers even when a browser resolves a domain to loopback.
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=["localhost", "127.0.0.1", "api", "contentiq_api", "testserver"],
    www_redirect=False,
)

app.include_router(health.router)
app.include_router(ingest.router)
app.include_router(content.router)
app.include_router(recommend.router)
app.include_router(insights.router)
app.include_router(predict.router)