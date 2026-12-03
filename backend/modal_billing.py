"""Crediti Modal rimasti nel mese, letti dalla fatturazione di Modal (Workspace.billing.summary).

Modal non espone il saldo dei crediti: espone la spesa del ciclo (metered_cost), le rettifiche (crediti del piano,
sconti) e quanto verrà fatturato (billed_cost). I crediti rimasti si ricavano quindi dal credito mensile del piano,
variabile di repository MODAL_CREDIT_USD (predefinito 30 $, piano Starter con carta), meno la spesa del mese.
billed_cost invece è la cifra vera di Modal: se è sopra zero si sta pagando di tasca propria.

Credenziali: se il secret Modal "mysogni-web-billing" contiene BILLING_TOKEN_ID/BILLING_TOKEN_SECRET si usano quelle
(copiate dal workflow dagli stessi secret del deploy), altrimenti quelle del container.
"""

import os
import time
from datetime import UTC, datetime

CREDIT_USD = float(os.environ.get("MYSOGNI_MODAL_CREDIT_USD", "") or "30")
CACHE_S = 300  # la fatturazione di Modal non si aggiorna in tempo reale: inutile chiederla a ogni /health

_cache: dict = {"at": 0.0, "value": None}


def _client():
    import modal

    token_id = os.environ.get("BILLING_TOKEN_ID", "").strip()
    token_secret = os.environ.get("BILLING_TOKEN_SECRET", "").strip()
    if token_id and token_secret and token_id != "unset":
        return modal.Client.from_credentials(token_id, token_secret)
    return None


def _fetch(now: datetime) -> dict:
    import modal

    summary = modal.Workspace.from_context(client=_client()).billing.summary()
    return summarize(summary.metered_cost, summary.billed_cost, summary.adjustments, now)


def summarize(metered, billed, adjustments, now: datetime) -> dict:
    spent = round(float(metered), 2)
    return {
        "enabled": True,
        "credit_usd": CREDIT_USD,
        "spent_usd_month": spent,
        "credits_usd_left": round(max(CREDIT_USD - spent, 0.0), 2),
        "billed_usd_month": round(float(billed), 2),
        "adjustments": {str(k): round(float(v), 2) for k, v in (adjustments or {}).items() if float(v) != 0},
        "as_of": now.strftime("%Y-%m-%dT%H:%MZ"),
    }


def status(force: bool = False) -> dict:
    """Riepilogo del mese in corso, con cache di CACHE_S secondi. Non solleva mai: un errore non deve rompere /health."""
    if not force and _cache["value"] is not None and time.time() - _cache["at"] < CACHE_S:
        return _cache["value"]
    try:
        value = _fetch(datetime.now(UTC))
    except Exception as exc:
        value = {"enabled": False, "credit_usd": CREDIT_USD, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        # Errore: si riprova al prossimo giro di cache, ma senza martellare Modal.
    _cache.update(at=time.time(), value=value)
    return value
