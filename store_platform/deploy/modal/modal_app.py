"""Modal cloud runtime for Mumchimp (Store.Api + Store.Web) off retired OKE.

Hosts:
  - Store.Api (.NET 9 + single-writer SQLite on persistent Modal Volume `/data/store.db`)
    built from `store_platform/src/Store.Api/Dockerfile` (`max_containers=1` enforced).
  - Store.Web (Next.js standalone on port 3000)
    built from `store_platform/src/Store.Web/Dockerfile`.

Secrets are injected via Modal Secret `mumchimp-store-api-env` (never hardcoded).
Public domains `mumchimp.com`, `www.mumchimp.com`, and `api.mumchimp.com` front these
endpoints through Cloudflare Edge `public-sites-edge`.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

APP_NAME = "mumchimp-store"
VOLUME_NAME = "mumchimp-store-data"
SECRET_NAME = "mumchimp-store-api-env"
API_PORT = 8080
WEB_PORT = 3000
API_MAX_CONTAINERS = 1  # SQLite single-writer invariant; never scale > 1.
API_MIN_CONTAINERS = 1
WEB_MIN_CONTAINERS = 1

STORE_PLATFORM_DIR = Path(__file__).resolve().parents[2]
API_DOCKERFILE = STORE_PLATFORM_DIR / "src" / "Store.Api" / "Dockerfile"
WEB_CONTEXT_DIR = STORE_PLATFORM_DIR / "src" / "Store.Web"
WEB_DOCKERFILE = WEB_CONTEXT_DIR / "Dockerfile"


def build_web_build_args(env: dict[str, str] | None = None) -> dict[str, str]:
    """Assemble Next.js build-time public URLs and optional publishable keys."""
    src = os.environ if env is None else env
    api_url = (src.get("NEXT_PUBLIC_API_URL") or "https://api.mumchimp.com").strip().rstrip("/")
    site_url = (src.get("NEXT_PUBLIC_SITE_URL") or "https://mumchimp.com").strip().rstrip("/")
    if not api_url.startswith("https://"):
        raise ValueError(f"NEXT_PUBLIC_API_URL must be https://, got {api_url!r}")
    if not site_url.startswith("https://"):
        raise ValueError(f"NEXT_PUBLIC_SITE_URL must be https://, got {site_url!r}")
    args = {
        "NEXT_PUBLIC_API_URL": api_url,
        "NEXT_PUBLIC_SITE_URL": site_url,
    }
    for optional in (
        "NEXT_PUBLIC_STRIPE_PUBLISHABLE_KEY",
        "NEXT_PUBLIC_GOOGLE_SITE_VERIFICATION",
        "NEXT_PUBLIC_BING_SITE_VERIFICATION",
    ):
        val = (src.get(optional) or "").strip()
        if val:
            args[optional] = val
    return args


def build_api_env() -> dict[str, str]:
    """Static non-secret production config for Store.Api."""
    return {
        "ASPNETCORE_URLS": f"http://+:{API_PORT}",
        "ASPNETCORE_ENVIRONMENT": "Production",
        "ConnectionStrings__DefaultConnection": "Data Source=/data/store.db",
        "STORE_ALLOWED_ORIGIN": "https://mumchimp.com,https://www.mumchimp.com",
        "STORE_STOREFRONT_URL": "https://mumchimp.com",
        "STORE_PUBLIC_URL": "https://api.mumchimp.com",
        "Email__WebBaseUrl": "https://mumchimp.com",
    }


try:
    import modal
except ImportError:  # pragma: no cover - local unit-test environments without modal installed
    modal = None


if modal is not None:  # pragma: no cover - executed by `modal deploy`
    app = modal.App(APP_NAME)
    store_volume = modal.Volume.from_name(VOLUME_NAME, create_if_missing=True)
    api_secret = modal.Secret.from_name(SECRET_NAME)

    api_image = modal.Image.from_dockerfile(
        path=str(API_DOCKERFILE),
        context_dir=str(STORE_PLATFORM_DIR),
    )

    web_image = modal.Image.from_dockerfile(
        path=str(WEB_DOCKERFILE),
        context_dir=str(WEB_CONTEXT_DIR),
        build_args=build_web_build_args(),
    )

    @app.function(
        image=api_image,
        volumes={"/data": store_volume},
        secrets=[api_secret],
        cpu=1.0,
        memory=1024,
        min_containers=API_MIN_CONTAINERS,
        max_containers=API_MAX_CONTAINERS,
        scaledown_window=300,
    )
    @modal.concurrent(max_inputs=64)
    @modal.web_server(port=API_PORT, startup_timeout=60)
    def store_api() -> None:
        env = os.environ.copy()
        for k, v in build_api_env().items():
            env.setdefault(k, v)
        subprocess.Popen(["dotnet", "Store.Api.dll"], cwd="/app", env=env)

    @app.function(
        image=web_image,
        cpu=1.0,
        memory=1024,
        min_containers=WEB_MIN_CONTAINERS,
        scaledown_window=300,
    )
    @modal.concurrent(max_inputs=100)
    @modal.web_server(port=WEB_PORT, startup_timeout=60)
    def store_web() -> None:
        env = os.environ.copy()
        env.setdefault("NODE_ENV", "production")
        env.setdefault("PORT", str(WEB_PORT))
        env.setdefault("HOSTNAME", "0.0.0.0")
        subprocess.Popen(["node", "server.js"], cwd="/app", env=env)
