"""08A.8C.5 — Immediate nonblocking supervisor admission."""
from __future__ import annotations

import asyncio
import threading
import time

import pytest
from fastapi import HTTPException

from backend.services import business_pdf_text as pdf_text
from backend.tests.test_business_direct_publication_07i5b1 import _make_text_pdf


@pytest.fixture(autouse=True)
def _reset_admission():
    with pdf_text.admission._sync:
        pdf_text.admission.active = 0
        pdf_text.admission.live_workers = 0
        pdf_text.admission._procs.clear()
        pdf_text.admission._reservations.clear()
        pdf_text.admission._legacy_last = None  # type: ignore[attr-defined]
    sem = pdf_text.admission._lifecycle_sem
    while sem.acquire(blocking=False):
        pass
    for _ in range(pdf_text.PDF_EXTRACT_MAX_LIFECYCLES):
        try:
            sem.release()
        except ValueError:
            break
    yield
    with pdf_text.admission._sync:
        pdf_text.admission.active = 0
        pdf_text.admission.live_workers = 0
        pdf_text.admission._procs.clear()
        pdf_text.admission._reservations.clear()
        pdf_text.admission._legacy_last = None  # type: ignore[attr-defined]


def _good_pdf() -> bytes:
    return _make_text_pdf(
        [
            "Bu marka urunu dogal malzemelerle uretilir ve uc ay iade hakki vardir.",
            "Destek ekibi hafta ici yanit verir. Kargo ucretsiz kampanyalar duyurulur.",
        ]
    )


def _sem_available() -> int:
    n = 0
    while pdf_text.admission._lifecycle_sem.acquire(blocking=False):
        n += 1
    for _ in range(n):
        pdf_text.admission._lifecycle_sem.release()
    return n


@pytest.mark.asyncio
async def test_seventh_submission_immediate_busy_heartbeat_continues():
    assert pdf_text.PDF_EXTRACT_MAX_LIFECYCLES == 6
    for _ in range(6):
        assert pdf_text.admission._lifecycle_sem.acquire(blocking=False)

    heartbeats: list[float] = []

    async def heartbeat():
        t0 = time.monotonic()
        await asyncio.sleep(0.05)
        heartbeats.append(time.monotonic() - t0)

    hb = asyncio.create_task(heartbeat())
    t0 = time.monotonic()
    with pytest.raises(HTTPException) as exc:
        await pdf_text.extract_pdf_text_layer_async(_good_pdf())
    elapsed = time.monotonic() - t0
    await hb

    assert exc.value.detail == {"code": "pdf_extraction_busy"}
    assert elapsed < 0.25, f"busy must be immediate, took {elapsed:.3f}s"
    assert heartbeats and heartbeats[0] < 0.2, (
        f"heartbeat delayed significantly: {heartbeats}"
    )


@pytest.mark.asyncio
async def test_thread_startup_failure_restores_capacity_then_extract_works(monkeypatch):
    real_thread = threading.Thread
    calls = {"n": 0}

    class FlakyThread(real_thread):
        def start(self):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("thread_start_failed")
            return real_thread.start(self)

    monkeypatch.setattr(pdf_text.threading, "Thread", FlakyThread)

    before = _sem_available()
    with pytest.raises(HTTPException) as exc:
        await pdf_text.extract_pdf_text_layer_async(_good_pdf())
    assert exc.value.detail == {"code": "pdf_extractor_unavailable"}
    assert _sem_available() == before

    text, meta = await pdf_text.extract_pdf_text_layer_async(_good_pdf())
    assert len(text) >= pdf_text.MIN_EXTRACTED_CHARS
    assert meta["pageCount"] >= 1
    assert _sem_available() == before
    assert pdf_text.admission.snapshot_active() == 0
