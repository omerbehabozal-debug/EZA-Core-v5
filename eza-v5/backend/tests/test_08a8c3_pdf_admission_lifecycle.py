"""08A.8C.3 regression — adapted to 08A.8C.4 single-owner admission."""
from __future__ import annotations

import asyncio
import logging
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


class _StuckProc:
    pid = 424242

    def __init__(self) -> None:
        self._alive = True
        self.terminate_calls = 0
        self.kill_calls = 0
        self.join_calls = 0

    def is_alive(self) -> bool:
        return self._alive

    def terminate(self) -> None:
        self.terminate_calls += 1

    def kill(self) -> None:
        self.kill_calls += 1

    def join(self, timeout=None) -> None:  # noqa: ANN001
        self.join_calls += 1
        time.sleep(min(0.01, float(timeout or 0) or 0.01))


def test_reap_both_joins_expire_retains_admission(caplog):
    stuck = _StuckProc()
    with caplog.at_level(logging.WARNING, logger=pdf_text.__name__):
        assert pdf_text._reap_process(stuck) is False
    assert stuck.terminate_calls >= 1
    assert stuck.kill_calls >= 1
    assert stuck.join_calls >= 2

    res = pdf_text.admission.try_acquire_sync()
    assert res is not None
    res.retain_stuck(stuck)
    assert pdf_text.admission.active == 1
    assert res.release() is False
    assert pdf_text.admission.active == 1


@pytest.mark.asyncio
async def test_completed_workers_release_and_limit_never_exceeded():
    assert pdf_text.PDF_EXTRACT_ADMISSION == 2
    pdf = _good_pdf()
    peaks = {"active": 0, "live": 0}

    async def watch():
        while True:
            peaks["active"] = max(peaks["active"], pdf_text.admission.snapshot_active())
            peaks["live"] = max(peaks["live"], pdf_text.admission.snapshot_live())
            await asyncio.sleep(0.01)

    watcher = asyncio.create_task(watch())
    t1 = asyncio.create_task(pdf_text.extract_pdf_text_layer_async(pdf))
    t2 = asyncio.create_task(pdf_text.extract_pdf_text_layer_async(pdf))
    results = await asyncio.gather(t1, t2, return_exceptions=True)
    watcher.cancel()
    with pytest.raises(asyncio.CancelledError):
        await watcher

    assert all(not isinstance(r, BaseException) for r in results)
    assert peaks["active"] <= 2
    assert peaks["live"] <= 2
    assert pdf_text.admission.snapshot_active() == 0
    assert pdf_text.admission.snapshot_live() == 0

    text, meta = await pdf_text.extract_pdf_text_layer_async(pdf)
    assert len(text) >= pdf_text.MIN_EXTRACTED_CHARS
    assert meta["pageCount"] >= 1


@pytest.mark.asyncio
async def test_cancel_two_real_children_then_capacity_returns():
    pdf = _good_pdf()
    peaks = {"active": 0, "live": 0}

    async def watch():
        while True:
            peaks["active"] = max(peaks["active"], pdf_text.admission.snapshot_active())
            peaks["live"] = max(peaks["live"], pdf_text.admission.snapshot_live())
            await asyncio.sleep(0.01)

    watcher = asyncio.create_task(watch())
    t1 = asyncio.create_task(pdf_text.extract_pdf_text_layer_async(pdf))
    t2 = asyncio.create_task(pdf_text.extract_pdf_text_layer_async(pdf))
    await asyncio.sleep(0.12)
    t1.cancel()
    t2.cancel()
    out = await asyncio.gather(t1, t2, return_exceptions=True)
    assert all(isinstance(r, asyncio.CancelledError) for r in out)

    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if pdf_text.admission.snapshot_live() == 0 and pdf_text.admission.snapshot_active() == 0:
            break
        await asyncio.sleep(0.05)
    watcher.cancel()
    with pytest.raises(asyncio.CancelledError):
        await watcher

    assert peaks["active"] <= 2
    assert peaks["live"] <= 2
    assert pdf_text.admission.snapshot_active() == 0
    text, _meta = await pdf_text.extract_pdf_text_layer_async(pdf)
    assert len(text) >= pdf_text.MIN_EXTRACTED_CHARS


@pytest.mark.asyncio
async def test_timeout_still_controlled_on_real_child():
    good = _good_pdf()
    with pytest.raises(HTTPException) as timed:
        await asyncio.to_thread(
            pdf_text.extract_pdf_text_layer_in_process, good, deadline_seconds=0.0
        )
    assert timed.value.detail == {"code": "pdf_extraction_timeout"}
