"""Hard spending cap for OpenRouter, enforced before every request (all processes).

Ledger: .retract/openrouter/ledger.jsonl (append-only, flock-serialised). Before a request
the client RESERVES its worst-case cost; afterwards it COMMITS the provider-reported
actual cost (usage.cost) or RELEASES the reservation if nothing was charged.
Spent = max(committed + stale reservations, provider-reported key usage since baseline).
A request is refused if spent + open reservations + estimate would exceed
OPENROUTER_MAX_BUDGET_USD - OPENROUTER_SAFETY_MARGIN_USD. Once the cap is reached the
guard writes a permanent 'disable' event. For an independent hard stop, also set a
credit limit on the OpenRouter key itself (README, "Optional: OpenRouter").
"""
from __future__ import annotations

import os
import time
import uuid
from typing import Dict, Optional

from .. import config as rconfig
from .. import paths
from ..util import append_jsonl, file_lock, now_iso, parse_iso, read_jsonl, utcnow

LEDGER = paths.BUDGET_DIR / "ledger.jsonl"
LOCK = paths.BUDGET_DIR / "ledger.guard.lock"
RESERVATION_TTL_S = 30 * 60


class BudgetExceeded(RuntimeError):
    pass


class BudgetGuard:
    def __init__(self, cap_usd: float, max_usd: float, ledger=None):
        self.cap = float(cap_usd)
        self.max = float(max_usd)
        self.ledger = ledger or LEDGER
        self.lock = str(self.ledger) + ".guard.lock" if ledger else LOCK

    @classmethod
    def from_config(cls, cfg: Optional[rconfig.Config] = None) -> "BudgetGuard":
        cfg = cfg or rconfig.load()
        return cls(cfg.openrouter_internal_cap(), cfg.float("OPENROUTER_MAX_BUDGET_USD"))

    # ------------------------------------------------------------ state --
    def _state(self) -> Dict:
        evs = read_jsonl(self.ledger)
        reserves: Dict[str, dict] = {}
        closed = set()
        committed = 0.0
        calls = 0
        disabled = None
        baseline = None
        last_sync = None
        for e in evs:
            t = e.get("type")
            if t == "reserve":
                reserves[e["id"]] = e
            elif t == "commit":
                closed.add(e["id"])
                committed += float(e.get("actual") or 0.0)
                calls += 1
            elif t == "release":
                closed.add(e["id"])
            elif t == "disable":
                disabled = disabled or e
            elif t == "baseline":
                baseline = baseline or e
            elif t == "sync":
                last_sync = e
        now = utcnow()
        active = stale = 0.0
        n_active = 0
        for rid, r in reserves.items():
            if rid in closed:
                continue
            age = (now - (parse_iso(r.get("ts")) or now)).total_seconds()
            if age > RESERVATION_TTL_S:
                stale += float(r.get("amount") or 0.0)
            else:
                active += float(r.get("amount") or 0.0)
                n_active += 1
        provider_delta = None
        if baseline is not None and last_sync is not None:
            provider_delta = max(0.0, float(last_sync.get("provider_usage") or 0) -
                                 float(baseline.get("provider_usage") or 0))
        spent = max(committed + stale, provider_delta or 0.0)
        is_disabled = disabled is not None or spent >= self.cap - 1e-9
        return {"cap": self.cap, "max": self.max, "committed": round(committed, 6), "stale": round(stale, 6),
                "active_reserved": round(active, 6), "n_active": n_active, "provider_delta": provider_delta,
                "spent": round(spent, 6), "headroom": round(max(0.0, self.cap - spent - active), 6),
                "calls": calls, "disabled": is_disabled,
                "disabled_reason": (disabled or {}).get("reason") if disabled else
                ("cap reached" if is_disabled else None),
                "baseline": baseline, "last_sync": last_sync}

    def status(self) -> Dict:
        with file_lock(self.lock):
            return self._state()

    # ------------------------------------------------------------ ops ----
    def reserve(self, amount: float, purpose: str, model: str) -> str:
        amount = float(amount)
        if amount < 0:
            raise ValueError("negative reservation")
        with file_lock(self.lock):
            s = self._state()
            if s["disabled"]:
                raise BudgetExceeded(f"OpenRouter disabled: {s['disabled_reason']} (spent ${s['spent']:.4f} "
                                     f"of internal cap ${self.cap:.2f})")
            if s["spent"] + s["active_reserved"] + amount > self.cap + 1e-12:
                raise BudgetExceeded(
                    f"request worst-case ${amount:.4f} exceeds remaining budget ${s['headroom']:.4f} "
                    f"(spent ${s['spent']:.4f}, reserved ${s['active_reserved']:.4f}, cap ${self.cap:.2f})")
            rid = uuid.uuid4().hex
            append_jsonl(self.ledger, {"type": "reserve", "id": rid, "amount": round(amount, 8),
                                       "purpose": purpose[:200], "model": model, "ts": now_iso(),
                                       "pid": os.getpid()})
            return rid

    def commit(self, rid: str, actual: float, model: str = "", purpose: str = "", tokens_in: int = 0,
               tokens_out: int = 0, source: str = "usage.cost") -> None:
        with file_lock(self.lock):
            append_jsonl(self.ledger, {"type": "commit", "id": rid, "actual": round(float(actual), 8),
                                       "model": model, "purpose": purpose[:200], "tokens_in": int(tokens_in),
                                       "tokens_out": int(tokens_out), "source": source, "ts": now_iso()})
            s = self._state()
            if s["spent"] >= self.cap - 1e-9:
                append_jsonl(self.ledger, {"type": "disable", "ts": now_iso(),
                                           "reason": f"internal cap ${self.cap:.2f} reached"})

    def release(self, rid: str, reason: str = "") -> None:
        with file_lock(self.lock):
            append_jsonl(self.ledger, {"type": "release", "id": rid, "reason": reason[:300], "ts": now_iso()})

    def record_provider_usage(self, usage: float, limit: Optional[float] = None) -> None:
        with file_lock(self.lock):
            s = self._state()
            if s["baseline"] is None:
                append_jsonl(self.ledger, {"type": "baseline", "provider_usage": float(usage), "limit": limit,
                                           "ts": now_iso()})
            append_jsonl(self.ledger, {"type": "sync", "provider_usage": float(usage), "limit": limit,
                                       "ts": now_iso()})
            s = self._state()
            if s["spent"] >= self.cap - 1e-9 and not any(e.get("type") == "disable" for e in read_jsonl(self.ledger)):
                append_jsonl(self.ledger, {"type": "disable", "ts": now_iso(),
                                           "reason": "provider-reported usage reached internal cap"})

    def disable(self, reason: str) -> None:
        with file_lock(self.lock):
            append_jsonl(self.ledger, {"type": "disable", "ts": now_iso(), "reason": reason[:300]})


def print_status() -> int:
    cfg = rconfig.load()
    g = BudgetGuard.from_config(cfg)
    s = g.status()
    enabled = cfg.bool("OPENROUTER_ENABLED")
    has_key = bool(cfg.str("OPENROUTER_API_KEY"))
    print(f"OpenRouter enabled={enabled} key={'set' if has_key else 'missing'}")
    print(f"  hard maximum (config)    ${s['max']:.2f}")
    print(f"  internal cap (max-margin) ${s['cap']:.2f}")
    print(f"  spent                    ${s['spent']:.4f}  (committed ${s['committed']:.4f}, stale reservations ${s['stale']:.4f})")
    if s["provider_delta"] is not None:
        print(f"  provider-reported since first use  ${s['provider_delta']:.4f}")
    print(f"  open reservations        ${s['active_reserved']:.4f} ({s['n_active']})")
    print(f"  remaining headroom       ${s['headroom']:.4f}")
    print(f"  paid calls               {s['calls']}")
    print(f"  status                   {'DISABLED: ' + str(s['disabled_reason']) if s['disabled'] else 'active'}")
    return 0
