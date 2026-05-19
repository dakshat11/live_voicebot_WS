from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from app.api.v1.websocket import router as ws_router
from app.api.v1.dev import router as dev_router

app = FastAPI(
    title="Live Voicebot",
    description="A live voicebot application built with FastAPI.",
    version="1.0.0",
)

app.include_router(ws_router)
app.include_router(dev_router)
app.mount("/frontend", StaticFiles(directory="frontend", html=True), name="frontend")

@app.get("/")
def health_check():
    return {"status": "ok", "frontend": "/frontend/index.html"}


# uvicorn main:app --host 127.0.0.1 --port 8000
