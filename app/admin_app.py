"""Optional standalone admin server using the same authorization and upload APIs."""

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware

from app.auth import admin_login, router as auth_router, Token
from app.core.http_security import configure_http_security
from app.core.rate_limits import configure_rate_limiting
from app.core.captcha import configure_captcha
from app.main import admin_api, cors_origins, frontend_dir, http_settings

app = FastAPI(
    debug=False,
    title="GramSevak Admin",
    docs_url=None if http_settings.production else "/docs",
    redoc_url=None if http_settings.production else "/redoc",
    openapi_url=None if http_settings.production else "/openapi.json",
)
configure_rate_limiting(app)
configure_captcha(app)
app.add_middleware(
    CORSMiddleware, allow_origins=cors_origins, allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)
configure_http_security(app, http_settings)
app.mount("/assets", StaticFiles(directory=str(frontend_dir / "assets")), name="assets")


@app.get("/")
def root():
    return FileResponse(frontend_dir / "admin.html")


@app.get("/style_admin.css")
def serve_admin_css():
    return FileResponse(frontend_dir / "style_admin.css", media_type="text/css")


@app.get("/loader.css")
def serve_loader_css():
    return FileResponse(frontend_dir / "loader.css", media_type="text/css")


@app.get("/style_neo.css")
def serve_style_neo():
    return FileResponse(frontend_dir / "style_neo.css", media_type="text/css")


@app.get("/script_admin.js")
def serve_admin_js():
    return FileResponse(frontend_dir / "script_admin.js", media_type="application/javascript")


@app.get("/favicon.ico")
def favicon():
    return FileResponse(frontend_dir / "assets" / "gramsevak_logo.svg", media_type="image/svg+xml")


@app.get("/health")
def health_check():
    return {"status": "ok"}


# Keep the old admin login URL, with the same hardened implementation.
app.add_api_route("/login", admin_login, methods=["POST"], response_model=Token)
app.include_router(auth_router)
app.include_router(admin_api)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=5000, proxy_headers=False, access_log=False, server_header=False)
