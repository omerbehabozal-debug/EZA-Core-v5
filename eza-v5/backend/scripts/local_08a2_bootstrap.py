"""08A.2/08A.3 — disposable local Business runtime bootstrap (no production).

Creates schema on eza_08a2_local (Vector1536 → TEXT; no pgvector).
Seeds Yeşil Bakery + OVI Mimarlık verified Business owners with real cover bytes.

Usage (from eza-v5 with PYTHONPATH set):
  python -m backend.scripts.local_08a2_bootstrap
"""
from __future__ import annotations

import asyncio
import os
import sys
import uuid
from pathlib import Path

# Ensure eza-v5 on path
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://eza_test:eza_test@127.0.0.1:55432/eza_08a2_local",
)
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:56379/0")
os.environ.setdefault("ENV", "dev")
os.environ.setdefault("EZA_MIRROR_IMAGE_PROVIDER", "mock")
os.environ.setdefault("BILIGN_LOCAL_FIXTURE_OVERRIDE", "true")
os.environ.setdefault("BILIGN_BUSINESS_ENABLED", "true")

from sqlalchemy.ext.compiler import compiles  # noqa: E402


def _patch_vector_as_text() -> None:
    from backend.models.business_yansi import Vector1536

    @compiles(Vector1536, "postgresql")
    def _pg_vector_as_text(type_, compiler, **kw):  # noqa: ARG001
        return "TEXT"


def _fixture_cover_png() -> bytes:
    """Minimal valid PNG (64×64) — content-addressed library storage."""
    from io import BytesIO

    from PIL import Image

    img = Image.new("RGB", (64, 64), color=(34, 98, 58))
    buf = BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


async def _ensure_user_profile_columns(db) -> None:
    """Align disposable schema with session /me SELECT columns."""
    from sqlalchemy import text

    for sql in (
        "ALTER TABLE production_users ADD COLUMN IF NOT EXISTS public_display_name VARCHAR(48)",
        "ALTER TABLE production_users ADD COLUMN IF NOT EXISTS public_avatar_url VARCHAR(512)",
        "ALTER TABLE production_users ADD COLUMN IF NOT EXISTS public_avatar_revision BIGINT NOT NULL DEFAULT 0",
        "ALTER TABLE production_users ADD COLUMN IF NOT EXISTS public_avatar_data BYTEA",
        "ALTER TABLE production_users ADD COLUMN IF NOT EXISTS public_avatar_mime VARCHAR(32)",
    ):
        await db.execute(text(sql))
    await db.commit()


async def _ensure_cover_asset(db, *, biz, owner, brand: str, png: bytes) -> None:
    """Create or repair a publishable cover with a real SHA-256 storage locator."""
    from sqlalchemy import select

    from backend.models.business_brand_assets import BusinessBrandAsset
    from backend.services.business_yansi import brand_asset_library as library
    from backend.services.business_yansi.brand_assets import normalize_asset

    locator = library.store_image(biz.id, png)
    # Validate locator shape matches production regex (64-char digest).
    normalize_asset(
        business_id=biz.id,
        asset_type="image",
        title=f"{brand} kapak",
        locator_kind="storage",
        locator=locator,
    )

    existing = await db.scalar(
        select(BusinessBrandAsset).where(
            BusinessBrandAsset.business_id == biz.id,
            BusinessBrandAsset.asset_type == "image",
            BusinessBrandAsset.status == "published",
        )
    )
    if existing is None:
        db.add(
            BusinessBrandAsset(
                id=uuid.uuid4(),
                business_id=biz.id,
                asset_type="image",
                title=f"{brand} kapak",
                caption="",
                locator_kind="storage",
                locator=locator,
                public_allowed=True,
                status="published",
                revision=1,
                created_by=owner.id,
                approved_by=owner.id,
            )
        )
        return

    # Repair invalid fixture locators (e.g. 32-char uuid.hex) without dropping the row id
    # so already-published V2 covers keep their coverAssetId pin.
    try:
        normalize_asset(
            business_id=biz.id,
            asset_type="image",
            title=existing.title or f"{brand} kapak",
            locator_kind=existing.locator_kind or "storage",
            locator=existing.locator,
        )
        # Locator shape OK — ensure bytes exist on disk.
        library.read_stored_image(biz.id, existing.locator)
    except Exception:
        existing.locator_kind = "storage"
        existing.locator = locator
        existing.public_allowed = True
        existing.status = "published"
        if existing.approved_by is None:
            existing.approved_by = owner.id
        existing.revision = int(existing.revision or 0) + 1


async def main() -> None:
    _patch_vector_as_text()
    from backend.config import get_settings

    get_settings.cache_clear()  # type: ignore[attr-defined]

    from backend.core.utils.dependencies import init_db, engine
    from backend.models.production import User
    from backend.models.business_yansi import BusinessProfile
    from backend.services import production_auth as auth
    from backend.services import tenant_provisioning as tp
    from backend.services.business_yansi.product_authorization import PRODUCT_BUSINESS
    from backend.services.business_yansi.video_authority import update_brand_verification
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy import select

    import backend.models.standalone_conversations  # noqa: F401
    import backend.models.business_yansi  # noqa: F401
    import backend.models.business_brand_assets  # noqa: F401
    import backend.models.yansi_v2_conversation_draft  # noqa: F401
    import backend.models.yansi_knowledge_bundle  # noqa: F401
    import backend.models.mirror_network  # noqa: F401

    from backend.core.utils import dependencies as deps

    deps.ALEMBIC_OWNED_TABLES = frozenset()

    print("[08a2] init_db (full local create_all)…")
    await init_db()
    print("[08a2] schema ready")

    png = _fixture_cover_png()

    fixtures = [
        {
            "email": "yesil.bakery@example.com",
            "password": "LocalTest123!",
            "brand": "Yeşil Bakery",
            "slug": "yesil-bakery",
            "display": "Yeşil Bakery QA",
        },
        {
            "email": "ovi.mimarlik@example.com",
            "password": "LocalTest123!",
            "brand": "OVI Mimarlık",
            "slug": "ovi-mimarlik",
            "display": "OVI Mimarlık QA",
        },
    ]

    async with AsyncSession(engine, expire_on_commit=False) as db:
        await _ensure_user_profile_columns(db)

        for fx in fixtures:
            existing = await db.scalar(
                select(User).where(User.email == fx["email"].lower())
            )
            if existing is None:
                owner = await auth.create_user(
                    db,
                    email=fx["email"],
                    password=fx["password"],
                    public_display_name=fx["display"],
                    commit=False,
                )
            else:
                owner = existing

            biz = await db.scalar(
                select(BusinessProfile).where(BusinessProfile.slug == fx["slug"])
            )
            if biz is None:
                provisioned = await tp.provision_brand_tenant(
                    db,
                    owner_user_id=owner.id,
                    brand_name=fx["brand"],
                    slug=fx["slug"],
                    description=f"Local QA fixture — {fx['brand']}",
                    product_kind=PRODUCT_BUSINESS,
                    product_revision=1,
                )
                biz = provisioned.business
                await db.flush()
                await update_brand_verification(
                    db, biz.id, verified=True, official=False, status="active"
                )
            else:
                await update_brand_verification(
                    db, biz.id, verified=True, official=False, status="active"
                )

            await _ensure_cover_asset(
                db, biz=biz, owner=owner, brand=fx["brand"], png=png
            )

            await db.commit()
            await db.refresh(biz)
            print(
                f"[08a2] OK {fx['brand']} id={biz.id} owner={fx['email']} "
                f"verified={biz.verified}"
            )

    print("[08a2] bootstrap complete")
    print("LOGIN: yesil.bakery@example.com / LocalTest123!")
    print("LOGIN: ovi.mimarlik@example.com / LocalTest123!")


if __name__ == "__main__":
    asyncio.run(main())
