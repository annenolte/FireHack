"""akira backend. FastAPI app and route registration."""

import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend import config
from backend.routes import calls, ws_dashboard, ws_twilio

logging.basicConfig(
    level=logging.DEBUG,
    format="%(asctime)s %(levelname)-5s %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)
logging.getLogger("websockets").setLevel(logging.INFO)

app = FastAPI(title="Akira")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(calls.router)
app.include_router(ws_twilio.router)
app.include_router(ws_dashboard.router)


@app.get("/health")
async def health():
    return {
        "ok": True,
        "public_host": config.PUBLIC_HOST or None,
        "missing_twilio": config.missing_twilio(),
        "openai_key": bool(config.OPENAI_API_KEY),
        "model": config.REALTIME_MODEL,
    }
