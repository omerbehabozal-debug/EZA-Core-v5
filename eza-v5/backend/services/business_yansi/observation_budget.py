"""USD ceilings for Business media observation vision calls.

Separate from Cover AI and live-answer budgets. Fail closed when Redis is
unreachable or daily limits are not configured. Process-local memory is only
for unit tests.
"""
from __future__ import annotations

import asyncio
import logging
import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_UP
from typing import Any, Literal

logger = logging.getLogger(__name__)

DAILY_USD = "BILIGN_BUSINESS_MEDIA_OBSERVATIONS_DAILY_USD"
BUSINESS_DAILY_USD = "BILIGN_BUSINESS_MEDIA_OBSERVATIONS_BUSINESS_DAILY_USD"
REQUEST_USD = "BILIGN_BUSINESS_MEDIA_OBSERVATIONS_REQUEST_USD"
INPUT_USD_PER_MILLION = "BILIGN_BUSINESS_MEDIA_OBSERVATIONS_INPUT_USD_PER_MILLION"
OUTPUT_USD_PER_MILLION = "BILIGN_BUSINESS_MEDIA_OBSERVATIONS_OUTPUT_USD_PER_MILLION"

# gpt-4o-mini list prices (USD / 1M tokens).
_DEFAULT_INPUT = Decimal("0.15")
_DEFAULT_OUTPUT = Decimal("0.60")
# Conservative reserves: image ~2833 vision tokens + prompt; video ≤4 frames.
_DEFAULT_IMAGE_REQUEST = Decimal("0.002")
_DEFAULT_VIDEO_REQUEST = Decimal("0.006")

_MICRO = Decimal("1000000")
REDIS_CLIENT_BUDGET_SECONDS = 2.0
REDIS_EVAL_BUDGET_SECONDS = 2.0

Outcome = Literal["settled", "release", "uncertain"]

_RESERVE_SCRIPT = """
local biz = KEYS[1]
local plat = KEYS[2]
local lease = KEYS[3]
local biz_lim = tonumber(ARGV[1])
local plat_lim = tonumber(ARGV[2])
local reserve = tonumber(ARGV[3])
local ttl = tonumber(ARGV[4])
local token = ARGV[5]
local function read_int(key)
  local v = redis.call('GET', key)
  if not v then return 0 end
  return tonumber(v) or 0
end
if read_int(biz) + reserve > biz_lim then return {'deny', 'budget_business'} end
if read_int(plat) + reserve > plat_lim then return {'deny', 'budget_platform'} end
local function bump(key, amount)
  local n = redis.call('INCRBY', key, amount)
  if n == amount then redis.call('PEXPIRE', key, ttl) end
end
bump(biz, reserve)
bump(plat, reserve)
redis.call('HSET', lease, 'token', token, 'reserve_micro', tostring(reserve), 'biz', biz, 'plat', plat, 'state', 'reserved')
redis.call('PEXPIRE', lease, ttl)
return {'ok', token}
"""

_SETTLE_SCRIPT = """
local lease = KEYS[1]
local token = ARGV[1]
local mode = ARGV[2]
local actual = tonumber(ARGV[3]) or 0
local stored = redis.call('HGET', lease, 'token')
if not stored or stored ~= token then return {'miss'} end
local state = redis.call('HGET', lease, 'state')
if state ~= 'reserved' then return {'already'} end
local reserve = tonumber(redis.call('HGET', lease, 'reserve_micro') or '0') or 0
local biz = redis.call('HGET', lease, 'biz') or ''
local plat = redis.call('HGET', lease, 'plat') or ''
local function adj(key, delta)
  if key == nil or key == '' or delta == 0 then return end
  if delta < 0 then
    local v = tonumber(redis.call('GET', key) or '0') or 0
    local nextv = v + delta
    if nextv <= 0 then redis.call('DEL', key) else redis.call('SET', key, tostring(nextv), 'KEEPTTL') end
  else
    redis.call('INCRBY', key, delta)
  end
end
if mode == 'release' then
  adj(biz, -reserve)
  adj(plat, -reserve)
  redis.call('HSET', lease, 'state', 'released')
  return {'released'}
end
if mode == 'uncertain' then
  redis.call('HSET', lease, 'state', 'uncertain')
  return {'uncertain'}
end
if actual < 0 then actual = 0 end
local delta = actual - reserve
adj(biz, delta)
adj(plat, delta)
redis.call('HSET', lease, 'state', 'settled', 'actual_micro', tostring(actual))
return {'settled'}
"""

_MEMORY_LOCK = asyncio.Lock()
_MEMORY_COUNTERS: dict[str, int] = {}
_MEMORY_LEASES: dict[str, dict[str, Any]] = {}


class ObservationBudgetError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class ObservationReservation:
    token: str
    lease_key: str
    reserve_micro: int
    business_id: str
    day: str


def reset_observation_budget_for_tests() -> None:
    _MEMORY_COUNTERS.clear()
    _MEMORY_LEASES.clear()


def _env_decimal(name: str, default: Decimal | None = None) -> Decimal | None:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = Decimal(raw)
    except Exception:
        return default
    if not value.is_finite() or value < 0:
        return default
    return value


def _usd_to_micro(usd: Decimal) -> int:
    return int((usd * _MICRO).to_integral_value(rounding=ROUND_UP))


def _micro_to_usd(micro: int) -> Decimal:
    return (Decimal(micro) / _MICRO).quantize(Decimal("0.00000001"))


def utc_day_key(now: datetime | None = None) -> str:
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc).strftime("%Y%m%d")


def budget_configured() -> bool:
    """True when a platform daily USD ceiling is present."""
    return _env_decimal(DAILY_USD) is not None


def request_reserve_usd(*, kind: str) -> Decimal:
    configured = _env_decimal(REQUEST_USD)
    if configured is not None:
        return configured
    if kind == "video":
        return _DEFAULT_VIDEO_REQUEST
    return _DEFAULT_IMAGE_REQUEST


def estimate_actual_micro(*, input_tokens: int | None, output_tokens: int | None, reserve_micro: int) -> int:
    """Charge measured tokens when both counts exist; otherwise keep the reserve."""
    if type(input_tokens) is not int or type(output_tokens) is not int:
        return reserve_micro
    if input_tokens < 0 or output_tokens < 0:
        return reserve_micro
    in_rate = _env_decimal(INPUT_USD_PER_MILLION, _DEFAULT_INPUT) or _DEFAULT_INPUT
    out_rate = _env_decimal(OUTPUT_USD_PER_MILLION, _DEFAULT_OUTPUT) or _DEFAULT_OUTPUT
    usd = (Decimal(input_tokens) * in_rate + Decimal(output_tokens) * out_rate) / Decimal(1_000_000)
    return max(0, _usd_to_micro(usd))


def _limits(business_id: str, *, kind: str) -> tuple[int, int, int]:
    platform = _env_decimal(DAILY_USD)
    if platform is None:
        raise ObservationBudgetError("observation_budget_not_configured")
    business = _env_decimal(BUSINESS_DAILY_USD, platform) or platform
    reserve = request_reserve_usd(kind=kind)
    if reserve <= 0:
        raise ObservationBudgetError("observation_budget_not_configured")
    return _usd_to_micro(business), _usd_to_micro(platform), _usd_to_micro(reserve)


def _keys(day: str, business_id: str) -> tuple[str, str, str]:
    bid = str(business_id).lower()
    return (
        f"biz_media_obs:usd:biz:{bid}:{day}",
        f"biz_media_obs:usd:plat:{day}",
        f"biz_media_obs:lease:{bid}:{uuid.uuid4().hex}",
    )


def _use_memory_ledger() -> bool:
    try:
        from backend.config import get_settings

        settings = get_settings()
        return bool(getattr(settings, "TESTING", False)) or (
            (os.getenv("BILIGN_OBSERVATION_BUDGET_MEMORY") or "").strip().lower()
            in {"1", "true", "yes", "on"}
        )
    except Exception:
        return (os.getenv("BILIGN_OBSERVATION_BUDGET_MEMORY") or "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }


async def _redis():
    from backend.core.utils.dependencies import get_redis

    try:
        return await asyncio.wait_for(get_redis(), REDIS_CLIENT_BUDGET_SECONDS)
    except Exception:
        return None


async def _eval(script: str, keys: list[str], args: list):
    redis = await _redis()
    if redis is None:
        raise ObservationBudgetError("observation_budget_unavailable")
    try:
        return await asyncio.wait_for(
            redis.eval(script, len(keys), *keys, *args),
            REDIS_EVAL_BUDGET_SECONDS,
        )
    except ObservationBudgetError:
        raise
    except Exception as exc:
        logger.warning("observation_budget_eval_unavailable reason=%s", type(exc).__name__)
        raise ObservationBudgetError("observation_budget_unavailable") from exc


async def reserve_observation(business_id, *, kind: str = "image") -> ObservationReservation:
    """Reserve daily USD before a paid vision call. Fail closed on deny/misconfig."""
    from backend.services.business_yansi.service import uid

    bid = str(uid(business_id)).lower()
    biz_lim, plat_lim, reserve_micro = _limits(bid, kind=kind)
    day = utc_day_key()
    ttl_ms = 86_400_000
    if _use_memory_ledger():
        return await _memory_reserve(bid, day, biz_lim, plat_lim, reserve_micro, ttl_ms)
    biz_key, plat_key, lease_key = _keys(day, bid)
    token = uuid.uuid4().hex
    result = await _eval(
        _RESERVE_SCRIPT,
        [biz_key, plat_key, lease_key],
        [str(biz_lim), str(plat_lim), str(reserve_micro), str(ttl_ms), token],
    )
    if not result or result[0] != "ok":
        code = result[1] if result and len(result) > 1 else "observation_budget_unavailable"
        if code == "budget_business":
            raise ObservationBudgetError("observation_budget_business")
        if code == "budget_platform":
            raise ObservationBudgetError("observation_budget_platform")
        raise ObservationBudgetError("observation_budget_unavailable")
    return ObservationReservation(
        token=token,
        lease_key=lease_key,
        reserve_micro=reserve_micro,
        business_id=bid,
        day=day,
    )


async def settle_observation(
    reservation: ObservationReservation | None,
    *,
    outcome: Outcome,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
) -> None:
    if reservation is None:
        return
    actual = estimate_actual_micro(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        reserve_micro=reservation.reserve_micro,
    )
    if _use_memory_ledger():
        await _memory_settle(reservation, outcome=outcome, actual_micro=actual)
        return
    mode = "release" if outcome == "release" else ("uncertain" if outcome == "uncertain" else "settle")
    try:
        await _eval(
            _SETTLE_SCRIPT,
            [reservation.lease_key],
            [reservation.token, mode, str(actual if mode == "settle" else 0)],
        )
    except ObservationBudgetError:
        logger.warning("observation_budget_settle_failed outcome=%s", outcome)


async def _memory_reserve(
    business_id: str,
    day: str,
    biz_lim: int,
    plat_lim: int,
    reserve_micro: int,
    ttl_ms: int,
) -> ObservationReservation:
    biz_key = f"biz_media_obs:usd:biz:{business_id}:{day}"
    plat_key = f"biz_media_obs:usd:plat:{day}"
    lease_key = f"biz_media_obs:lease:{business_id}:{uuid.uuid4().hex}"
    token = uuid.uuid4().hex
    async with _MEMORY_LOCK:
        biz = int(_MEMORY_COUNTERS.get(biz_key, 0))
        plat = int(_MEMORY_COUNTERS.get(plat_key, 0))
        if biz + reserve_micro > biz_lim:
            raise ObservationBudgetError("observation_budget_business")
        if plat + reserve_micro > plat_lim:
            raise ObservationBudgetError("observation_budget_platform")
        _MEMORY_COUNTERS[biz_key] = biz + reserve_micro
        _MEMORY_COUNTERS[plat_key] = plat + reserve_micro
        _MEMORY_LEASES[lease_key] = {
            "token": token,
            "reserve_micro": reserve_micro,
            "biz": biz_key,
            "plat": plat_key,
            "state": "reserved",
            "ttl_ms": ttl_ms,
        }
    return ObservationReservation(
        token=token,
        lease_key=lease_key,
        reserve_micro=reserve_micro,
        business_id=business_id,
        day=day,
    )


async def _memory_settle(
    reservation: ObservationReservation,
    *,
    outcome: Outcome,
    actual_micro: int,
) -> None:
    async with _MEMORY_LOCK:
        lease = _MEMORY_LEASES.get(reservation.lease_key)
        if not lease or lease.get("token") != reservation.token:
            return
        if lease.get("state") != "reserved":
            return
        reserve = int(lease.get("reserve_micro") or 0)
        biz = lease.get("biz") or ""
        plat = lease.get("plat") or ""

        def adj(key: str, delta: int) -> None:
            if not key or delta == 0:
                return
            cur = int(_MEMORY_COUNTERS.get(key, 0))
            nxt = cur + delta
            if nxt <= 0:
                _MEMORY_COUNTERS.pop(key, None)
            else:
                _MEMORY_COUNTERS[key] = nxt

        if outcome == "release":
            adj(biz, -reserve)
            adj(plat, -reserve)
            lease["state"] = "released"
            return
        if outcome == "uncertain":
            lease["state"] = "uncertain"
            return
        adj(biz, actual_micro - reserve)
        adj(plat, actual_micro - reserve)
        lease["state"] = "settled"


def snapshot_limits() -> dict[str, Any]:
    """Non-secret diagnostics for deploy reports."""
    platform = _env_decimal(DAILY_USD)
    business = _env_decimal(BUSINESS_DAILY_USD, platform)
    request = _env_decimal(REQUEST_USD)
    return {
        DAILY_USD: None if platform is None else format(platform, "f"),
        BUSINESS_DAILY_USD: None if business is None else format(business, "f"),
        REQUEST_USD: None if request is None else format(request, "f"),
        "budgetConfigured": platform is not None,
        "defaultImageReserveUsd": format(_DEFAULT_IMAGE_REQUEST, "f"),
        "defaultVideoReserveUsd": format(_DEFAULT_VIDEO_REQUEST, "f"),
    }
