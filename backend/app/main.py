from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

from app.routers import content, health, ingest, insights, predict, recommend

app = FastAPI(title="ContentIQ API")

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


app.add_middleware(
    CORSMiddleware,
    allow_origins=[UI_ORIGIN],
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
)

app.include_router(health.router)
app.include_router(ingest.router)
app.include_router(content.router)
app.include_router(recommend.router)
app.include_router(insights.router)
app.include_router(predict.router)