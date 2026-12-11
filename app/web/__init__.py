from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

WEB_DIR = Path(__file__).parent


def install_pages(app: FastAPI) -> None:
    app.mount("/assets", StaticFiles(directory=WEB_DIR / "assets"), name="assets")

    @app.get("/", include_in_schema=False)
    def sandbox() -> FileResponse:
        return FileResponse(WEB_DIR / "sandbox.html", media_type="text/html")

    @app.get("/docs", include_in_schema=False)
    def reference() -> FileResponse:
        return FileResponse(WEB_DIR / "reference.html", media_type="text/html")
