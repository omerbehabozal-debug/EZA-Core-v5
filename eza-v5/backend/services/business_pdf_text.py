"""Bounded PDF text-layer extraction for Business simple creation (08A.8C.5).

Text-layer only via pypdf. No OCR. No external document services.

A single supervised worker lifecycle owns admission acquisition, child-process
creation, extraction, deadline enforcement, termination, reaping, and
exactly-once admission release. The HTTP request coroutine never independently
owns or releases worker capacity. Supervisor permits are acquired nonblocking.
"""
from __future__ import annotations

import asyncio
import io
import logging
import multiprocessing as mp
import sys
import threading
import time
from typing import Any

from backend.services.business_yansi.service import fail

logger = logging.getLogger(__name__)

# Hard limits — fail closed before unbounded work.
MAX_PDF_BYTES = 8 * 1024 * 1024  # 8 MiB
MAX_PDF_PAGES = 40
MAX_EXTRACTED_CHARS = 50_000
MIN_EXTRACTED_CHARS = 8

# Resource control (reuse admission pattern from video_upload_gate).
PDF_EXTRACT_ADMISSION = 2
PDF_EXTRACT_WAIT_SECONDS = 5.0
PDF_EXTRACT_DEADLINE_SECONDS = 15.0
PDF_EXTRACT_MEMORY_BYTES = 256 * 1024 * 1024
PDF_EXTRACT_REAP_SECONDS = 2.0

# Soft cap on concurrent supervised lifecycle threads (admitted + waiters).
PDF_EXTRACT_MAX_LIFECYCLES = PDF_EXTRACT_ADMISSION + 4


def pdf_extraction_limits() -> dict[str, Any]:
    return {
        "maxBytes": MAX_PDF_BYTES,
        "maxPages": MAX_PDF_PAGES,
        "maxExtractedChars": MAX_EXTRACTED_CHARS,
        "minExtractedChars": MIN_EXTRACTED_CHARS,
        "ocrEnabled": False,
        "externalProcessing": False,
        "library": "pypdf",
        "admissionLimit": PDF_EXTRACT_ADMISSION,
        "waitSeconds": PDF_EXTRACT_WAIT_SECONDS,
        "deadlineSeconds": PDF_EXTRACT_DEADLINE_SECONDS,
        "memoryBytes": PDF_EXTRACT_MEMORY_BYTES,
        "processIsolated": True,
    }


async def read_pdf_upload_bounded(upload) -> bytes:
    """Read at most MAX_PDF_BYTES+1 from a multipart upload (reject oversized).

    Does not claim to prevent upstream multipart buffering at the ASGI/proxy layer.
    """
    data = await upload.read(MAX_PDF_BYTES + 1)
    if len(data) > MAX_PDF_BYTES:
        fail("pdf_too_large", 422)
    return data


class AdmissionReservation:
    """Exactly-once admission reservation owned by one supervised lifecycle."""

    __slots__ = ("_admission", "_lock", "_released", "proc", "id")

    _next_id = 0
    _id_lock = threading.Lock()

    def __init__(self, admission: "PdfExtractAdmission") -> None:
        self._admission = admission
        self._lock = threading.Lock()
        self._released = False
        self.proc: Any | None = None
        with AdmissionReservation._id_lock:
            AdmissionReservation._next_id += 1
            self.id = AdmissionReservation._next_id

    @property
    def released(self) -> bool:
        with self._lock:
            return self._released

    def attach_proc(self, proc: Any) -> None:
        with self._lock:
            self.proc = proc

    def release(self) -> bool:
        """Release capacity at most once. True when this call performed the release.

        Refuses to release while an attached child process is still alive — capacity
        stays with this reservation until reaping is confirmed (or the proc later dies
        and ``release_dead_retained`` retries this same exactly-once path).
        """
        with self._lock:
            if self._released:
                return False
            proc = self.proc
            if proc is not None:
                try:
                    alive = bool(proc.is_alive())
                except Exception:
                    alive = False
                if alive:
                    return False
            self._released = True
            self.proc = None
        return self._admission._finish_release(self, proc)

    def retain_stuck(self, proc: Any) -> None:
        """Keep reservation held while a child remains alive after failed reaps."""
        with self._lock:
            if self._released:
                return
            self.proc = proc
        self._admission._mark_retained(self, proc)
        logger.warning(
            "pdf_extract_worker_stuck pid=%s reservation=%s admission_retained=1",
            getattr(proc, "pid", None),
            self.id,
        )


class PdfExtractAdmission:
    """Bounded admission table. Releases occur only via AdmissionReservation.release."""

    def __init__(self, limit: int = PDF_EXTRACT_ADMISSION) -> None:
        self.limit = limit
        self.active = 0
        self.live_workers = 0
        self._sync = threading.Lock()
        self._procs: set[Any] = set()
        self._reservations: set[AdmissionReservation] = set()
        self._lifecycle_sem = threading.BoundedSemaphore(PDF_EXTRACT_MAX_LIFECYCLES)

    def try_acquire_sync(self) -> AdmissionReservation | None:
        """Acquire one reservation or return None. May finalize dead retained owners first."""
        self.release_dead_retained()
        with self._sync:
            if self.active >= self.limit:
                return None
            self.active += 1
            res = AdmissionReservation(self)
            self._reservations.add(res)
            return res

    def release_dead_retained(self) -> None:
        """Ask stuck reservation owners to release if their child is now dead.

        Decrements happen only inside ``AdmissionReservation.release`` (exactly-once),
        never by a parallel sweep owner.
        """
        with self._sync:
            candidates = [
                r for r in list(self._reservations) if r.proc is not None and not r.released
            ]
        pending: list[AdmissionReservation] = []
        for res in candidates:
            proc = res.proc
            if proc is None:
                continue
            try:
                alive = bool(proc.is_alive())
            except Exception:
                alive = False
            if not alive:
                pending.append(res)
        for res in pending:
            res.release()

    def _finish_release(self, res: AdmissionReservation, proc: Any | None) -> bool:
        with self._sync:
            if res not in self._reservations:
                return False
            self._reservations.discard(res)
            if proc is not None:
                self._procs.discard(proc)
            if self.active:
                self.active -= 1
            self.live_workers = len(self._procs)
            return True

    def _mark_retained(self, res: AdmissionReservation, proc: Any) -> None:
        with self._sync:
            if res.released:
                return
            if proc is not None:
                self._procs.add(proc)
            self._reservations.add(res)
            self.live_workers = len(self._procs)

    def register_worker(self, proc: Any) -> None:
        with self._sync:
            self._procs.add(proc)
            self.live_workers = len(self._procs)

    def unregister_worker(self, proc: Any) -> None:
        with self._sync:
            self._procs.discard(proc)
            self.live_workers = len(self._procs)

    def snapshot_live(self) -> int:
        self.release_dead_retained()
        with self._sync:
            return len(self._procs)

    def snapshot_active(self) -> int:
        self.release_dead_retained()
        with self._sync:
            return self.active

    # --- Legacy helpers used by older tests (delegate to reservation model) ---

    async def try_acquire(self) -> bool:
        res = await asyncio.to_thread(self.try_acquire_sync)
        if res is None:
            return False
        # Legacy callers expect a bare bool and later release_sync — stash for release_sync.
        with self._sync:
            self._legacy_last = res  # type: ignore[attr-defined]
        return True

    def release_sync(self) -> bool:
        with self._sync:
            res = getattr(self, "_legacy_last", None)
            self._legacy_last = None  # type: ignore[attr-defined]
        if res is not None:
            return res.release()
        with self._sync:
            if self.active:
                self.active -= 1
                return True
            return False

    def retain_stuck_worker(self, proc: Any) -> None:
        """Test helper — attach a synthetic retained reservation for a live proc."""
        with self._sync:
            self._procs.add(proc)
            self.live_workers = len(self._procs)
            # Find an unreleased reservation without a proc, or create accounting only.
            for res in self._reservations:
                if not res.released and res.proc is None:
                    res.attach_proc(proc)
                    return
            # No open reservation: keep proc visible for live count only.


admission = PdfExtractAdmission()


def _apply_child_resource_limits() -> None:
    """Best-effort OS limits in the child. No-op on Windows (kill enforces deadline)."""
    if sys.platform == "win32":
        return
    try:
        import resource

        soft_mem = PDF_EXTRACT_MEMORY_BYTES
        resource.setrlimit(resource.RLIMIT_AS, (soft_mem, soft_mem))
        cpu = max(1, int(PDF_EXTRACT_DEADLINE_SECONDS))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_PDF_BYTES * 2, MAX_PDF_BYTES * 2))
    except Exception:
        return


def _child_extract(conn, pdf_bytes: bytes) -> None:
    """Child entry — must stay picklable at module scope for spawn."""
    _apply_child_resource_limits()
    try:
        text, meta = extract_pdf_text_layer(pdf_bytes)
        conn.send({"ok": True, "text": text, "meta": meta})
    except Exception as exc:
        detail = getattr(exc, "detail", None)
        status = getattr(exc, "status_code", None)
        if isinstance(detail, dict) and status:
            conn.send({"ok": False, "status": int(status), "detail": detail})
        else:
            conn.send(
                {
                    "ok": False,
                    "status": 422,
                    "detail": {"code": "pdf_malformed"},
                }
            )
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _reap_process(proc: Any) -> bool:
    """Terminate/kill + timed joins. True only when the worker is confirmed dead."""
    if proc is None:
        return True
    try:
        alive = bool(proc.is_alive())
    except Exception:
        alive = False
    if not alive:
        try:
            proc.join(0)
        except Exception:
            pass
        return True
    try:
        proc.terminate()
    except Exception:
        pass
    try:
        proc.join(PDF_EXTRACT_REAP_SECONDS)
    except Exception:
        pass
    try:
        alive = bool(proc.is_alive())
    except Exception:
        alive = False
    if not alive:
        return True
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.join(PDF_EXTRACT_REAP_SECONDS)
    except Exception:
        pass
    try:
        alive = bool(proc.is_alive())
    except Exception:
        alive = False
    if alive:
        logger.warning(
            "pdf_extract_worker_stuck pid=%s admission_retained=1",
            getattr(proc, "pid", None),
        )
        return False
    return True


def _kill_process(proc: Any) -> None:
    _reap_process(proc)


def _acquire_admission_sync(
    *,
    cancel_event: threading.Event | None = None,
    wait_seconds: float = PDF_EXTRACT_WAIT_SECONDS,
) -> AdmissionReservation | None:
    """Wait for a reservation. Returns None if cancelled before acquire."""
    deadline = time.monotonic() + wait_seconds
    while True:
        if cancel_event is not None and cancel_event.is_set():
            return None
        admission.release_dead_retained()
        res = admission.try_acquire_sync()
        if res is not None:
            return res
        if time.monotonic() >= deadline:
            fail("pdf_extraction_busy", 503)
        if cancel_event is not None:
            cancel_event.wait(0.05)
        else:
            time.sleep(0.05)


async def _acquire_admission(*, wait_seconds: float = PDF_EXTRACT_WAIT_SECONDS) -> None:
    """Test/compat wrapper: acquire then stash legacy handle for release_sync."""
    res = await asyncio.to_thread(_acquire_admission_sync, wait_seconds=wait_seconds)
    if res is None:
        fail("pdf_extraction_busy", 503)
    with admission._sync:
        admission._legacy_last = res  # type: ignore[attr-defined]


def extract_pdf_text_layer_in_process(
    pdf_bytes: bytes,
    *,
    deadline_seconds: float = PDF_EXTRACT_DEADLINE_SECONDS,
    proc_box: dict[str, Any] | None = None,
    cancel_event: threading.Event | None = None,
    process_factory=None,
) -> tuple[str, dict[str, Any]]:
    """Run extraction in a child process; kill on deadline or cancel.

    Does not own admission. ``process_factory`` may return a started proc double
    for tests; default spawns a real child.
    """
    payload: dict[str, Any] | None = None
    parent_conn = None
    proc: Any = None

    if process_factory is not None:
        proc = process_factory()
        if proc_box is not None:
            proc_box["proc"] = proc
        admission.register_worker(proc)
    else:
        ctx = mp.get_context("spawn")
        parent_conn, child_conn = ctx.Pipe(duplex=False)
        proc = ctx.Process(target=_child_extract, args=(child_conn, bytes(pdf_bytes)))
        try:
            proc.start()
        except BaseException:
            try:
                child_conn.close()
            except Exception:
                pass
            try:
                parent_conn.close()
            except Exception:
                pass
            raise
        if proc_box is not None:
            proc_box["proc"] = proc
        admission.register_worker(proc)
        try:
            child_conn.close()
        except Exception:
            pass

    try:
        if cancel_event is not None and cancel_event.is_set():
            _reap_process(proc)
            fail("pdf_extraction_cancelled", 499)
        deadline_at = time.monotonic() + max(0.0, float(deadline_seconds))
        while True:
            if cancel_event is not None and cancel_event.is_set():
                _reap_process(proc)
                fail("pdf_extraction_cancelled", 499)
            remaining = deadline_at - time.monotonic()
            if remaining <= 0:
                _reap_process(proc)
                fail("pdf_extraction_timeout", 422)
            if parent_conn is not None and parent_conn.poll(min(0.05, remaining)):
                payload = parent_conn.recv()
                break
            if parent_conn is None:
                # Test double: wait until cancel/deadline or proc signals done via not alive
                # after a short poll interval.
                time.sleep(min(0.05, remaining))
                if not proc.is_alive() and getattr(proc, "payload", None) is not None:
                    payload = proc.payload
                    break
        if not _reap_process(proc):
            fail("pdf_extraction_timeout", 422)
    finally:
        if parent_conn is not None:
            try:
                parent_conn.close()
            except Exception:
                pass
        if proc is not None:
            if _reap_process(proc):
                admission.unregister_worker(proc)
                if proc_box is not None:
                    proc_box["proc"] = None
            # else: leave registered; supervised lifecycle retains reservation

    if not isinstance(payload, dict) or not payload.get("ok"):
        detail = (payload or {}).get("detail") if isinstance(payload, dict) else None
        status = (payload or {}).get("status", 422) if isinstance(payload, dict) else 422
        if isinstance(detail, dict):
            from fastapi import HTTPException

            raise HTTPException(status_code=int(status), detail=detail)
        fail("pdf_malformed", 422)
    return payload["text"], payload["meta"]


def _supervised_lifecycle(
    pdf_bytes: bytes,
    *,
    cancel_event: threading.Event,
    result_box: dict[str, Any],
    error_box: dict[str, BaseException],
    done: threading.Event,
    hooks: dict[str, Any] | None = None,
) -> None:
    """Single owner: acquire → spawn → extract → reap → exactly-once release."""
    hooks = hooks or {}
    reservation: AdmissionReservation | None = None
    proc_box: dict[str, Any] = {"proc": None}
    try:
        if "after_lifecycle_start" in hooks:
            hooks["after_lifecycle_start"]()
        reservation = _acquire_admission_sync(cancel_event=cancel_event)
        if reservation is None:
            # Cancelled before acquire — nothing to release.
            return
        if "after_acquire" in hooks:
            hooks["after_acquire"](reservation)
        if cancel_event.is_set():
            return
        if "before_process_start" in hooks:
            hooks["before_process_start"](reservation)
        if cancel_event.is_set():
            return
        process_factory = hooks.get("process_factory")
        try:
            if "process_start_error" in hooks:
                raise hooks["process_start_error"]
            result_box["value"] = extract_pdf_text_layer_in_process(
                pdf_bytes,
                proc_box=proc_box,
                cancel_event=cancel_event,
                process_factory=process_factory,
            )
        except BaseException as exc:  # noqa: BLE001
            error_box["exc"] = exc
        finally:
            proc = proc_box.get("proc")
            if proc is not None:
                reservation.attach_proc(proc)
                if not _reap_process(proc):
                    reservation.retain_stuck(proc)
                    return
                admission.unregister_worker(proc)
                proc_box["proc"] = None
    except BaseException as exc:  # noqa: BLE001
        error_box.setdefault("exc", exc)
    finally:
        if reservation is not None:
            # Exactly-once: safe if retain_stuck held (release no-ops until proc dies
            # and release_dead_retained asks the same reservation to release).
            if reservation.proc is not None:
                try:
                    alive = bool(reservation.proc.is_alive())
                except Exception:
                    alive = False
                if alive:
                    # Still retained — do not release.
                    pass
                else:
                    reservation.release()
            else:
                reservation.release()
        done.set()
        try:
            admission._lifecycle_sem.release()
        except ValueError:
            pass


def _release_lifecycle_permit_once(held: dict[str, bool]) -> None:
    """Return one supervisor permit exactly once (startup-failure / lifecycle end)."""
    if not held.get("held"):
        return
    held["held"] = False
    try:
        admission._lifecycle_sem.release()
    except ValueError:
        pass


async def extract_pdf_text_layer_async(
    pdf_bytes: bytes,
    *,
    hooks: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Admitted, deadline-bounded, process-isolated extraction.

    Spawns one supervised lifecycle thread that owns admission end-to-end.
    Cancelling this coroutine only sets ``cancel_event``; it never releases capacity.

    Supervisor capacity is acquired nonblocking: exhaustion returns
    ``pdf_extraction_busy`` immediately without parking the event loop.
    """
    # Immediate nonblocking supervisor admit — never sync-wait on the event loop.
    if not admission._lifecycle_sem.acquire(blocking=False):
        fail("pdf_extraction_busy", 503)

    permit = {"held": True}
    cancel_event = threading.Event()
    result_box: dict[str, Any] = {}
    error_box: dict[str, BaseException] = {}
    done = threading.Event()

    try:
        thread = threading.Thread(
            target=_supervised_lifecycle,
            args=(pdf_bytes,),
            kwargs={
                "cancel_event": cancel_event,
                "result_box": result_box,
                "error_box": error_box,
                "done": done,
                "hooks": hooks,
            },
            name="pdf-extract-lifecycle",
            daemon=True,
        )
        try:
            thread.start()
        except BaseException:
            # Startup failed before the lifecycle could run its finally — return permit.
            _release_lifecycle_permit_once(permit)
            fail("pdf_extractor_unavailable", 503)
            raise  # pragma: no cover — fail() raises
    except BaseException:
        # Thread() construction failure (or fail() above): ensure unused permit is freed.
        _release_lifecycle_permit_once(permit)
        raise

    # Lifecycle thread owns the permit from here (releases in its finally).
    permit["held"] = False

    try:
        while not done.is_set():
            try:
                await asyncio.sleep(0.05)
            except asyncio.CancelledError:
                cancel_event.set()
                raise
        await asyncio.to_thread(thread.join, PDF_EXTRACT_REAP_SECONDS)
    except asyncio.CancelledError:
        cancel_event.set()
        raise

    if "exc" in error_box:
        raise error_box["exc"]
    if "value" not in result_box:
        # Cancelled before produce, or acquire aborted — treat as cancellation.
        fail("pdf_extraction_cancelled", 499)
    return result_box["value"]


def extract_pdf_text_layer(pdf_bytes: bytes) -> tuple[str, dict[str, Any]]:
    """Extract embedded text from a PDF. Controlled errors for bad inputs.

    Intended to run inside the admitted child process (or unit tests). Output
    truncation does not bound intermediate parser memory — process RLIMIT/kill does.
    """
    if not isinstance(pdf_bytes, (bytes, bytearray)) or not pdf_bytes:
        fail("pdf_empty", 422)
    data = bytes(pdf_bytes)
    if len(data) > MAX_PDF_BYTES:
        fail("pdf_too_large", 422)
    if not data.startswith(b"%PDF"):
        fail("unsupported_document_type", 422)

    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover
        fail("pdf_extractor_unavailable", 503)
        raise exc

    try:
        from pypdf.errors import FileNotDecryptedError, PdfReadError
    except ImportError:
        FileNotDecryptedError = Exception  # type: ignore[misc, assignment]
        PdfReadError = Exception  # type: ignore[misc, assignment]

    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
    except PdfReadError:
        fail("pdf_malformed", 422)
    except Exception:
        fail("pdf_malformed", 422)

    if getattr(reader, "is_encrypted", False):
        try:
            unlocked = reader.decrypt("")  # type: ignore[attr-defined]
        except Exception:
            unlocked = 0
        if not unlocked:
            fail("pdf_encrypted", 422)

    try:
        pages = reader.pages
        page_count = len(pages)
    except Exception:
        fail("pdf_malformed", 422)

    if page_count == 0:
        fail("pdf_empty", 422)
    if page_count > MAX_PDF_PAGES:
        fail("pdf_too_many_pages", 422)

    chunks: list[str] = []
    total = 0
    try:
        for page in pages:
            try:
                text = page.extract_text() or ""
            except Exception:
                text = ""
            text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
            if not text:
                continue
            remaining = MAX_EXTRACTED_CHARS - total
            if remaining <= 0:
                break
            if len(text) > remaining:
                text = text[:remaining]
            chunks.append(text)
            total += len(text)
            if total >= MAX_EXTRACTED_CHARS:
                break
    except FileNotDecryptedError:
        fail("pdf_encrypted", 422)
    except PdfReadError:
        fail("pdf_malformed", 422)

    combined = "\n\n".join(chunks).strip()
    if len(combined) < MIN_EXTRACTED_CHARS:
        fail("pdf_no_text_layer", 422)
    if len(combined) > MAX_EXTRACTED_CHARS:
        combined = combined[:MAX_EXTRACTED_CHARS]

    meta = {
        "pageCount": page_count,
        "extractedChars": len(combined),
        "truncated": total >= MAX_EXTRACTED_CHARS,
        "ocrUsed": False,
        **pdf_extraction_limits(),
    }
    return combined, meta
