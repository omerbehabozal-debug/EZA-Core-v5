"""08A.8C.5 BEFORE — reproduce nonblocking admission / startup permit defects.

PASS on pre-fix code; FAIL after the nonblocking fix.
"""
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
async def test_before_exhausted_supervisor_blocks_event_loop():
    """Defect 1: exhausted supervisor uses synchronous timed acquire and stalls."""
    for _ in range(pdf_text.PDF_EXTRACT_MAX_LIFECYCLES):
        assert pdf_text.admission._lifecycle_sem.acquire(blocking=False)

    t0 = time.monotonic()
    with pytest.raises(HTTPException) as exc:
        await pdf_text.extract_pdf_text_layer_async(_good_pdf())
    blocked = time.monotonic() - t0

    assert exc.value.detail == {"code": "pdf_extraction_busy"}
    # Pre-fix: synchronous wait delays ~PDF_EXTRACT_WAIT_SECONDS.
    assert blocked >= 0.5, f"pre-fix defect: expected blocking wait, got {blocked:.3f}s"


@pytest.mark.asyncio
async def test_before_thread_start_failure_leaks_supervisor_permit(monkeypatch):
    """Defect 2: Thread.start failure leaves the acquired supervisor permit held."""
    real_thread = threading.Thread

    class FailingThread(real_thread):
        def start(self):
            raise RuntimeError("thread_start_failed")

    monkeypatch.setattr(pdf_text.threading, "Thread", FailingThread)

    available_before = _sem_available()
    with pytest.raises(RuntimeError, match="thread_start_failed"):
        await pdf_text.extract_pdf_text_layer_async(_good_pdf())
    available_after = _sem_available()

    assert available_after == available_before - 1, (
        f"pre-fix defect: expected permit leak "
        f"(before={available_before}, after={available_after})"
    )
