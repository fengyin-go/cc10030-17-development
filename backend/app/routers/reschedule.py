"""改期协作只读视图：回答「换约/交接后，每个办理人还能办理什么」。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException

from app.services.reschedule_auth import (
    current_charterer_for_voyage,
    find_voyage_by_ref,
    receipt_linked_to_voyage,
    receipts_for_voyage,
    voyage_ref,
)
from app.store import store

router = APIRouter(prefix="/api", tags=["改期协作"])


def _receipt_state(receipt: dict[str, Any], owner: str, voyage: dict[str, Any]) -> dict[str, Any]:
    status = str(receipt.get("status", ""))
    linked = receipt_linked_to_voyage(receipt, voyage)
    charterer = str(receipt.get("承租方", ""))
    agent = str(receipt.get("办理人", ""))
    voyage_status = str(voyage.get("status", ""))
    if not linked:
        action, reason = "不可办理", f"回执关联航次 {receipt.get('航次编号', '')}，与当前航次不一致"
    elif voyage_status not in ("已签认", "待签认"):
        action, reason = "不可办理", f"航次当前状态为「{voyage_status}」，不能办理改期"
    elif status != "待使用":
        action, reason = "不可办理", f"回执状态为「{status}」"
    elif charterer != owner:
        action, reason = "不可办理", f"改期权限已归属「{owner or '无'}」，回执承租方为「{charterer}」"
    else:
        action, reason = "可办理", "回执仍关联本航次，且权限归属当前承租方"
    return {
        "回执编号": receipt.get("回执编号", ""),
        "承租方": charterer,
        "办理人": agent,
        "改期至": receipt.get("改期至", ""),
        "状态": status,
        "接续方": receipt.get("接续方", ""),
        "当前承租方": owner,
        "可办理": action,
        "说明": reason,
    }


@router.get("/voyage/{ref}/reschedule-status", response_model=dict)
def reschedule_status(ref: str) -> dict[str, Any]:
    """按航次查看改期回执的权限归属、每个办理人还能否办理。"""
    voyage = find_voyage_by_ref(ref)
    if voyage is None:
        raise HTTPException(status_code=404, detail=f"航次 {ref} 不存在")

    owner = current_charterer_for_voyage(voyage)
    receipts = [_receipt_state(row, owner, voyage) for row in receipts_for_voyage(voyage)]
    completed = [
        row for row in store.rows("reschedule_auth")
        if str(row.get("办妥航次", "")) == voyage_ref(voyage)
        and row.get("status") == "已使用"
    ]
    return {
        "航次编号": voyage_ref(voyage),
        "航次状态": voyage.get("status", ""),
        "计划离港": voyage.get("计划离港", ""),
        "当前承租方": owner,
        "改期回执": voyage.get("改期回执", ""),
        "已办妥改期": [
            {
                "回执编号": row.get("回执编号", ""),
                "承租方": row.get("承租方", ""),
                "办理人": row.get("实际办理人") or row.get("办理人", ""),
                "改期至": row.get("改期至", ""),
            }
            for row in completed
        ],
        "回执": receipts,
        "可继续办理": [
            {"办理人": row["办理人"], "回执编号": row["回执编号"]}
            for row in receipts if row["可办理"] == "可办理"
        ],
    }
