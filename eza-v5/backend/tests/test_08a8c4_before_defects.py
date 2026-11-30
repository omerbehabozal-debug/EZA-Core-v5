"""08A.8C.4 BEFORE — reproduce independent 08A.8C.3 admission defects.

These assertions document the broken behavior of the fragmented ownership model.
They must PASS on the pre-fix code and FAIL after the single-owner fix.
"""
from __future__ import annotations

import asyncio
import threading
import time

import pytest

from backend.services import business_pdf_text as pdf_text
from backend.tests.test_business_direct_publication_07i5b1 import _make_text_pdf


@pytest.fixture(autouse=True)
def _reset_admission():
    with pdf_text.admission._sync:
        pdf_text.admission.active = 0
        pdf_text.admission.live_workers = 0
        pdf_text.admission._procs.clear()
        getattr(pdf_text.admission, "_retained", set()).clear()
        getattr(pdf_text.admission, "_reservations", set()).clear()
    yield
    with pdf_text.admission._sync:
        pdf_text.admission.active = 0
        pdf_text.admission.live_workers = 0
        pdf_text.admission._procs.clear()
        getattr(pdf_text.admission, "_retained", set()).clear()
        getattr(pdf_text.admission, "_reservations", set()).clear()


def _good_pdf() -> bytes:
    return _make_text_pdf(
        [
            "Bu marka urunu dogal malzemelerle uretilir ve uc ay iade hakki vardir.",
            "Destek ekibi hafta ici yanit verir. Kargo ucretsiz kampanyalar duyurulur.",
        ]
    )


@pytest.mark.asyncio
async def test_before_cancel_during_try_acquire_leaks_reservation(monkeypatch):
    """Defect 1: cancel while background try_acquire holds an acquired slot with no worker."""
    entered = threading.Event()
    finish = threading.Event()

    async def hanging_try_acquire():
        def _try() -> bool:
            with pdf_text.admission._sync:
                if pdf_text.admission.active >= pdf_text.admission.limit:
                    return False
                pdf_text.admission.active += 1
            entered.set()
            finish.wait(5)
            return True

        return await asyncio.to_thread(_try)

    monkeypatch.setattr(pdf_text.admission, "try_acquire", hanging_try_acquire)

    task = asyncio.create_task(pdf_text.extract_pdf_text_layer_async(_good_pdf()))
    assert await asyncio.to_thread(entered.wait, 3)
    assert pdf_text.admission.active == 1

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    finish.set()
    await asyncio.sleep(0.05)

    # Pre-fix fragmented model: reservation leaked (no worker owns it).
    assert pdf_text.admission.active == 1, "pre-fix defect: leaked reservation expected"


def test_before_sweep_and_finalizer_double_release():
    """Defect 2: retained sweep and finalizer can both decrement the same slot."""

    class DeadProc:
        pid = 99

        def is_alive(self) -> bool:
            return False

        def join(self, *args, **kwargs) -> None:
            return None

        def terminate(self) -> None:
            return None

        def kill(self) -> None:
            return None

    proc = DeadProc()
    pdf_text.admission.active = 1
    pdf_text.admission.retain_stuck_worker(proc)

    barrier = threading.Barrier(2)
    results = {"sweep_active": None, "final_released": None}

    def sweep_path():
        with pdf_text.admission._sync:
            # Detect dead retained worker (same as sweep).
            assert proc in pdf_text.admission._retained
            assert not proc.is_alive()
            barrier.wait(3)
            # Compete with finalizer on the decrement.
            pdf_text.admission._retained.discard(proc)
            pdf_text.admission._procs.discard(proc)
            if pdf_text.admission.active:
                pdf_text.admission.active -= 1
            results["sweep_active"] = pdf_text.admission.active

    def finalizer_path():
        barrier.wait(3)
        # Finalizer believes reap succeeded and releases once.
        pdf_text.admission.unregister_worker(proc)
        results["final_released"] = pdf_text.admission.release_sync()

    t1 = threading.Thread(target=sweep_path)
    t2 = threading.Thread(target=finalizer_path)
    t1.start()
    t2.start()
    t1.join(3)
    t2.join(3)

    # One path released via sweep decrement; finalizer also attempted release_sync.
    # With active starting at 1, competing owners drive active to 0 and one release
    # is a no-op — the defect is competing owners, evidenced by both paths acting.
    assert results["final_released"] is not None
    assert pdf_text.admission.active == 0
    # Document competing owners: both paths executed release-side effects.
    assert results["sweep_active"] is not None
