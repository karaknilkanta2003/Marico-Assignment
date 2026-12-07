"""Retailers and the daily call list."""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, HTTPException, Query

from .. import repository as repo
from .. import scoring
from ..db import get_connection

router = APIRouter(tags=["retailers"])


@router.get("/retailers")
def list_retailers(language: str | None = None, distributor_id: str | None = None,
                   include_dnc: bool = True) -> list[dict]:
    return repo.list_retailers(language=language, distributor_id=distributor_id, include_dnc=include_dnc)


@router.get("/retailers/{retailer_id}")
def get_retailer(retailer_id: str, days_elapsed: int = Query(0, ge=0, le=365)) -> dict:
    """Profile, purchase history and the call plan (priority, recommendations, cross-sell) for the call screen."""
    c = get_connection()
    try:
        ctx = repo.get_retailer_context(retailer_id, c)
        if ctx is None:
            raise HTTPException(404, f"Unknown retailer {retailer_id}")
        plan = scoring.build_call_plan(retailer_id, days_elapsed=days_elapsed, now=datetime.now(), conn=c)
    finally:
        c.close()
    plan.pop("retailer", None)          # already in ctx
    return {**ctx, "plan": plan}


@router.get("/call-list")
def call_list(days_elapsed: int = Query(0, ge=0, le=365), include_ineligible: bool = False) -> list[dict]:
    """Today's prioritised retailers with score, reason codes and when to call."""
    return scoring.daily_call_list(now=datetime.now(), days_elapsed=days_elapsed,
                                   include_ineligible=include_ineligible)
