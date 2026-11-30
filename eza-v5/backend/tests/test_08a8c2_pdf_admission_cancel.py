"""08A.8C.2 — PDF admission held until worker reaped under cancellation."""
from __future__ import annotations

import asyncio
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
        getattr(pdf_text.admission, "_retained", set()).clear()
    yield
    with pdf_text.admission._sync:
        pdf_text.admission.active = 0
        pdf_text.admission.live_workers = 0
        pdf_text.admission._procs.clear()
        getattr(pdf_text.admission, "_retained", set()).clear()


def _good_pdf() -> bytes:
    return _make_text_pdf(
        [
            "Bu marka urunu dogal malzemelerle uretilir ve uc ay iade hakki vardir.",
            "Destek ekibi hafta ici yanit verir. Kargo ucretsiz kampanyalar duyurulur.",
        ]
    )


@pytest.mark.asyncio
async def test_cancel_two_extractions_never_exceeds_admission_two():
    assert pdf_text.PDF_EXTRACT_ADMISSION == 2
    pdf = _good_pdf()
    peaks = {"live": 0, "active": 0}

    async def watch():
        while True:
            peaks["live"] = max(peaks["live"], pdf_text.admission.snapshot_live())
            peaks["active"] = max(peaks["active"], pdf_text.admission.active)
            await asyncio.sleep(0.01)

    watcher = asyncio.create_task(watch())
    t1 = asyncio.create_task(pdf_text.extract_pdf_text_layer_async(pdf))
    t2 = asyncio.create_task(pdf_text.extract_pdf_text_layer_async(pdf))
    # Let workers start / admit.
    await asyncio.sleep(0.15)
    assert pdf_text.admission.active <= 2
    t1.cancel()
    t2.cancel()
    results = await asyncio.gather(t1, t2, return_exceptions=True)
    assert all(isinstance(r, asyncio.CancelledError) for r in results)

    # After cancel, wait until workers reaped and slots free.
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if pdf_text.admission.snapshot_live() == 0 and pdf_text.admission.active == 0:
            break
        await asyncio.sleep(0.05)
    watcher.cancel()
    with pytest.raises(asyncio.CancelledError):
        await watcher

    assert peaks["live"] <= 2
    assert peaks["active"] <= 2
    assert pdf_text.admission.snapshot_live() == 0
    assert pdf_text.admission.active == 0

    # Capacity available after cleanup — third request succeeds.
    text, meta = await pdf_text.extract_pdf_text_layer_async(pdf)
    assert len(text) >= pdf_text.MIN_EXTRACTED_CHARS
    assert meta["pageCount"] >= 1


@pytest.mark.asyncio
async def test_busy_and_timeout_still_controlled():
    pdf_text.admission.active = pdf_text.PDF_EXTRACT_ADMISSION
    try:
        with pytest.raises(HTTPException) as busy:
            await pdf_text._acquire_admission(wait_seconds=0.1)
        assert busy.value.detail == {"code": "pdf_extraction_busy"}
    finally:
        pdf_text.admission.active = 0

    good = _good_pdf()
    with pytest.raises(HTTPException) as timed:
        await asyncio.to_thread(
            pdf_text.extract_pdf_text_layer_in_process, good, deadline_seconds=0.0
        )
    assert timed.value.detail == {"code": "pdf_extraction_timeout"}
