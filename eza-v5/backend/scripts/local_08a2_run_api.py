"""08A.2 local API launcher — disposable DB only, mock AI, fixture override."""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://eza_test:eza_test@127.0.0.1:55432/eza_08a2_local",
)
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:56379/0")
os.environ.setdefault("ENV", "dev")
os.environ.setdefault("EZA_ENV", "dev")
os.environ.setdefault("EZA_MIRROR_IMAGE_PROVIDER", "mock")
os.environ.setdefault("BILIGN_LOCAL_FIXTURE_OVERRIDE", "true")
# Local QA only — production defaults remain False in source modules.
os.environ.setdefault("BILIGN_BUSINESS_ENABLED", "true")
os.environ.setdefault("JWT_SECRET", "local-08a2-dev-secret-not-for-prod")

from sqlalchemy.ext.compiler import compiles
from backend.models.business_yansi import Vector1536


@compiles(Vector1536, "postgresql")
def _pg_vector_as_text(type_, compiler, **kw):  # noqa: ARG001
    return "TEXT"


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("backend.main:app", host="127.0.0.1", port=8000, reload=False)
