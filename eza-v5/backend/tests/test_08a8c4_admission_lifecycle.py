"""08A.8C.4 — Single-owner supervised PDF admission lifecycle."""
from __future__ import annotations

import asyncio
import logging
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
    # Drain lifecycle semaphore to full capacity.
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
        time.sleep(min(0.005, float(timeout or 0) or 0.005))

    def mark_dead(self) -> None:
        self._alive = False


class _DoneProc:
    pid = 111
    payload = {"ok": True, "text": "ok text here enough chars", "meta": {"pageCount": 1}}

    def is_alive(self) -> bool:
        return False

    def terminate(self) -> None:
        return None

    def kill(self) -> None:
        return None

    def join(self, timeout=None) -> None:  # noqa: ANN001
        return None


@pytest.mark.asyncio
async def test_01_cancel_while_try_acquire_running():
    entered = threading.Event()
    finish = threading.Event()
    real_acquire = pdf_text._acquire_admission_sync

    def slow_acquire(*, cancel_event=None, wait_seconds=5.0):
        entered.set()
        # Block inside supervised acquire path.
        while not finish.is_set():
            if cancel_event is not None and cancel_event.is_set():
                return None
            finish.wait(0.05)
        return real_acquire(cancel_event=cancel_event, wait_seconds=wait_seconds)

    # Patch at module level used by supervised lifecycle.
    import backend.services.business_pdf_text as mod

    original = mod._acquire_admission_sync
    mod._acquire_admission_sync = slow_acquire  # type: ignore[assignment]
    try:
        task = asyncio.create_task(pdf_text.extract_pdf_text_layer_async(_good_pdf()))
        assert await asyncio.to_thread(entered.wait, 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        finish.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and pdf_text.admission.snapshot_active() != 0:
            await asyncio.sleep(0.02)
        assert pdf_text.admission.snapshot_active() == 0
        assert pdf_text.admission.snapshot_live() == 0
    finally:
        mod._acquire_admission_sync = original


@pytest.mark.asyncio
async def test_02_cancel_immediately_after_admission_acquisition():
    after_acq = threading.Event()
    resume = threading.Event()

    def hooks_after_acquire(reservation):
        after_acq.set()
        resume.wait(5)

    task = asyncio.create_task(
        pdf_text.extract_pdf_text_layer_async(
            _good_pdf(),
            hooks={"after_acquire": hooks_after_acquire},
        )
    )
    assert await asyncio.to_thread(after_acq.wait, 3)
    assert pdf_text.admission.snapshot_active() == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    resume.set()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and pdf_text.admission.snapshot_active() != 0:
        await asyncio.sleep(0.02)
    assert pdf_text.admission.snapshot_active() == 0


@pytest.mark.asyncio
async def test_03_cancel_before_child_process_start():
    gate = threading.Event()
    resume = threading.Event()

    def before_start(reservation):
        gate.set()
        resume.wait(5)

    task = asyncio.create_task(
        pdf_text.extract_pdf_text_layer_async(
            _good_pdf(),
            hooks={"before_process_start": before_start},
        )
    )
    assert await asyncio.to_thread(gate.wait, 3)
    assert pdf_text.admission.snapshot_active() == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    resume.set()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and pdf_text.admission.snapshot_active() != 0:
        await asyncio.sleep(0.02)
    assert pdf_text.admission.snapshot_active() == 0
    assert pdf_text.admission.snapshot_live() == 0


@pytest.mark.asyncio
async def test_04_child_process_start_failure():
    with pytest.raises(RuntimeError, match="spawn_failed"):
        await pdf_text.extract_pdf_text_layer_async(
            _good_pdf(),
            hooks={"process_start_error": RuntimeError("spawn_failed")},
        )
    assert pdf_text.admission.snapshot_active() == 0
    assert pdf_text.admission.snapshot_live() == 0


@pytest.mark.asyncio
async def test_05_repeated_cancellation_during_active_extraction():
    started = threading.Event()
    release_body = threading.Event()

    class SlowProc(_DoneProc):
        def is_alive(self) -> bool:
            if not release_body.is_set():
                started.set()
                return True
            return False

    def factory():
        return SlowProc()

    task = asyncio.create_task(
        pdf_text.extract_pdf_text_layer_async(
            _good_pdf(),
            hooks={"process_factory": factory},
        )
    )
    assert await asyncio.to_thread(started.wait, 3)
    task.cancel()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    task.cancel()
    release_body.set()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and pdf_text.admission.snapshot_active() != 0:
        await asyncio.sleep(0.02)
    assert pdf_text.admission.snapshot_active() == 0


def test_06_both_timed_joins_expire_retains_capacity(caplog):
    stuck = _StuckProc()
    with caplog.at_level(logging.WARNING, logger=pdf_text.__name__):
        assert pdf_text._reap_process(stuck) is False
    assert stuck.terminate_calls >= 1
    assert stuck.kill_calls >= 1
    assert stuck.join_calls >= 2

    res = pdf_text.admission.try_acquire_sync()
    assert res is not None
    res.attach_proc(stuck)
    res.retain_stuck(stuck)
    assert res.released is False
    assert pdf_text.admission.active == 1
    # Exactly-once: competing release attempts must not free while alive.
    assert res.release() is False
    assert pdf_text.admission.active == 1
    stuck.mark_dead()
    assert res.release() is True
    assert pdf_text.admission.active == 0


def test_07_concurrent_retained_sweep_and_finalizer_exactly_once():
    class DeadProc:
        pid = 77

        def is_alive(self) -> bool:
            return False

        def join(self, *a, **k) -> None:
            return None

        def terminate(self) -> None:
            return None

        def kill(self) -> None:
            return None

    res = pdf_text.admission.try_acquire_sync()
    assert res is not None
    proc = DeadProc()
    res.attach_proc(proc)
    res.retain_stuck(proc)
    assert pdf_text.admission.active == 1

    barrier = threading.Barrier(2)
    outcomes = {"sweep": None, "final": None}

    def sweep_path():
        barrier.wait(3)
        pdf_text.admission.release_dead_retained()
        outcomes["sweep"] = pdf_text.admission.active

    def finalizer_path():
        barrier.wait(3)
        outcomes["final"] = res.release()

    t1 = threading.Thread(target=sweep_path)
    t2 = threading.Thread(target=finalizer_path)
    t1.start()
    t2.start()
    t1.join(3)
    t2.join(3)

    assert pdf_text.admission.active == 0
    assert res.released is True
    # Exactly one of the two calls performed the decrement.
    assert outcomes["final"] in (True, False)
    if outcomes["final"] is True:
        # Sweep saw already-released reservation.
        assert outcomes["sweep"] == 0
    else:
        # Sweep performed the release via reservation.release().
        assert outcomes["sweep"] == 0


def test_08_exactly_once_reservation_release():
    res = pdf_text.admission.try_acquire_sync()
    assert res is not None
    assert pdf_text.admission.active == 1
    assert res.release() is True
    assert res.release() is False
    assert res.release() is False
    assert pdf_text.admission.active == 0


@pytest.mark.asyncio
async def test_09_limit_two_never_exceeded_and_10_capacity_recovers():
    assert pdf_text.PDF_EXTRACT_ADMISSION == 2
    pdf = _good_pdf()
    peaks = {"active": 0, "live": 0}

    async def watch():
        while True:
            peaks["active"] = max(peaks["active"], pdf_text.admission.snapshot_active())
            peaks["live"] = max(peaks["live"], pdf_text.admission.snapshot_live())
            await asyncio.sleep(0.01)

    watcher = asyncio.create_task(watch())
    results = await asyncio.gather(
        pdf_text.extract_pdf_text_layer_async(pdf),
        pdf_text.extract_pdf_text_layer_async(pdf),
        return_exceptions=True,
    )
    watcher.cancel()
    with pytest.raises(asyncio.CancelledError):
        await watcher
    assert all(not isinstance(r, BaseException) for r in results)
    assert peaks["active"] <= 2
    assert peaks["live"] <= 2
    assert pdf_text.admission.snapshot_active() == 0

    text, meta = await pdf_text.extract_pdf_text_layer_async(pdf)
    assert len(text) >= pdf_text.MIN_EXTRACTED_CHARS
    assert meta["pageCount"] >= 1


@pytest.mark.asyncio
async def test_11_actual_child_process_extraction_functional():
    text, meta = await pdf_text.extract_pdf_text_layer_async(_good_pdf())
    assert len(text) >= pdf_text.MIN_EXTRACTED_CHARS
    assert meta["pageCount"] >= 1
    assert pdf_text.admission.snapshot_active() == 0


@pytest.mark.asyncio
async def test_cancel_two_real_children_capacity_returns():
    pdf = _good_pdf()
    t1 = asyncio.create_task(pdf_text.extract_pdf_text_layer_async(pdf))
    t2 = asyncio.create_task(pdf_text.extract_pdf_text_layer_async(pdf))
    await asyncio.sleep(0.1)
    t1.cancel()
    t2.cancel()
    out = await asyncio.gather(t1, t2, return_exceptions=True)
    assert all(isinstance(r, asyncio.CancelledError) for r in out)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if pdf_text.admission.snapshot_active() == 0 and pdf_text.admission.snapshot_live() == 0:
            break
        await asyncio.sleep(0.05)
    assert pdf_text.admission.snapshot_active() == 0
    text, _ = await pdf_text.extract_pdf_text_layer_async(pdf)
    assert len(text) >= pdf_text.MIN_EXTRACTED_CHARS


@pytest.mark.asyncio
async def test_busy_still_controlled():
    pdf_text.admission.active = pdf_text.PDF_EXTRACT_ADMISSION
    try:
        with pytest.raises(HTTPException) as busy:
            await pdf_text._acquire_admission(wait_seconds=0.1)
        assert busy.value.detail == {"code": "pdf_extraction_busy"}
    finally:
        pdf_text.admission.active = 0
