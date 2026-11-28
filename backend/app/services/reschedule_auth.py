"""改期授权领域服务：已签认航次的临时改期授权回执与权限归属核对。

一张回执只覆盖「本航次、改期至某个明确时间」的一次推迟离港。回执随承租方
续租换约或临时代理交接而失效；已办妥的改期保留原回执，不再被后续交接覆盖。
"""
from __future__ import annotations

import threading
from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

# 同一航次的改期办理必须串行核对，避免两个办理人同时读到「待使用」回执
# 而各自办成一次相互冲突的推迟。
RESCHEDULE_LOCK = threading.RLock()


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def voyage_ref(voyage: dict[str, Any]) -> str:
    """航次的对外编号：优先取「航次编号」，否则按 id 生成 V{id}。"""
    ref = str(voyage.get("航次编号") or "").strip()
    return ref or f"V{voyage.get('id', '')}"


def _normalize_ref(value: Any) -> str:
    text = str(value or "").strip().upper()
    if text.isdigit():
        return f"V{text}"
    return text


def same_voyage_ref(left: Any, right: Any) -> bool:
    return _normalize_ref(left) == _normalize_ref(right)


def find_voyage_by_ref(ref: Any) -> dict[str, Any] | None:
    """按 V16 / 16 / 数字 id 查找航次。"""
    if isinstance(ref, int):
        return store.find("voyage", ref)
    text = str(ref or "").strip()
    if not text:
        return None
    for voyage in store.rows("voyage"):
        if same_voyage_ref(voyage_ref(voyage), text):
            return voyage
    if text.isdigit():
        return store.find("voyage", int(text))
    return None


def _vessel_aliases(voyage: dict[str, Any]) -> set[str]:
    """航次上的船舶标识可能写成船舶编号或船名，统一展开成可比较的集合。"""
    raw = str(voyage.get("船舶编号", "")).strip()
    aliases = {raw} if raw else set()
    if raw.isdigit():
        vessel = store.find("vessel", int(raw))
        if vessel is not None:
            aliases.add(str(vessel.get("id", "")))
            name = str(vessel.get("船名", "")).strip()
            if name:
                aliases.add(name)
    else:
        for vessel in store.rows("vessel"):
            if str(vessel.get("船名", "")).strip() == raw:
                aliases.add(str(vessel.get("id", "")))
                aliases.add(raw)
                break
    return aliases


def voyage_matches_vessel(voyage: dict[str, Any], ship: Any) -> bool:
    return str(ship or "").strip() in _vessel_aliases(voyage)


def current_charter_for_voyage(voyage: dict[str, Any]) -> dict[str, Any] | None:
    """航次当前生效的租船合约：同船舶、已签认、编号最大的一份。"""
    candidates = [
        charter for charter in store.rows("charter")
        if voyage_matches_vessel(voyage, charter.get("租用船舶", ""))
        and charter.get("status") == "已签认"
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda row: int(row.get("id", 0)))


def current_charterer_for_voyage(voyage: dict[str, Any]) -> str:
    charter = current_charter_for_voyage(voyage)
    if charter is not None:
        return str(charter.get("承租方") or "")
    return str(voyage.get("当前承租方") or "")


def receipts_for_voyage(voyage: dict[str, Any]) -> list[dict[str, Any]]:
    ref = voyage_ref(voyage)
    return [
        row for row in store.rows("reschedule_auth")
        if same_voyage_ref(row.get("航次编号", ""), ref)
    ]


def find_receipt(ref: Any) -> dict[str, Any] | None:
    text = str(ref or "").strip()
    if not text:
        return None
    for row in store.rows("reschedule_auth"):
        if str(row.get("回执编号", "")).strip() == text:
            return row
    if text.isdigit():
        return store.find("reschedule_auth", int(text))
    return None


def receipt_linked_to_voyage(receipt: dict[str, Any], voyage: dict[str, Any]) -> bool:
    return same_voyage_ref(receipt.get("航次编号", ""), voyage_ref(voyage))


def latest_used_receipt(voyage: dict[str, Any]) -> dict[str, Any] | None:
    """本航次最近一张已办妥的回执，供视图展示已办妥改期保留的原授权。"""
    used = [
        row for row in receipts_for_voyage(voyage)
        if row.get("status") == "已使用"
    ]
    if not used:
        return None
    return max(used, key=lambda row: int(row.get("id", 0)))


def _append_remark(entry: dict[str, Any], text: str) -> None:
    old = str(entry.get("备注说明") or "").strip()
    entry["备注说明"] = f"{old}；{text}" if old else text


def mark_unfulfilled(
    receipt: dict[str, Any],
    *,
    successor: str = "",
    reason: str = "",
) -> dict[str, Any]:
    """把尚未办妥的授权标记为「未办妥」，并写清接续方。"""
    receipt["status"] = "未办妥"
    receipt["pending"] = False
    receipt["abnormal"] = True
    if successor:
        receipt["接续方"] = successor
    if reason:
        _append_remark(receipt, reason)
    return receipt


def invalidate_pending_receipts(
    voyages: list[dict[str, Any]],
    *,
    charterer: str = "",
    successor: str = "",
    reason: str = "",
) -> list[str]:
    """承租方换约或代理交接后，处理尚未办理的回执；已办妥的回执原样保留。"""
    changed: list[str] = []
    for voyage in voyages:
        for receipt in receipts_for_voyage(voyage):
            if receipt.get("status") not in ("待签认", "待使用"):
                continue
            if charterer and str(receipt.get("承租方", "")) != charterer:
                continue
            mark_unfulfilled(receipt, successor=successor, reason=reason)
            changed.append(str(receipt.get("回执编号", "")))
    return changed


def next_receipt_no(voyage: dict[str, Any]) -> str:
    ref = voyage_ref(voyage)
    existing = {str(row.get("回执编号", "")) for row in store.rows("reschedule_auth")}
    seq = 1
    while f"RA-{ref}-{seq:03d}" in existing:
        seq += 1
    return f"RA-{ref}-{seq:03d}"


def sign_sequence(voyage: dict[str, Any]) -> str:
    """航次的签认批次：每次重新签认加一，用来判断两次改期是否落在同一签认窗口。"""
    return str(voyage.get("签认序") or "0")


def issue_receipt(
    *,
    voyage: dict[str, Any],
    charterer: str,
    agent: str,
    authorized_departure: str = "",
    auth_type: str = "临时改期（一次）",
    issued_at: str | None = None,
    remark: str = "",
) -> dict[str, Any]:
    """直接签发一张可用的回执（供租船合约动作调用）。"""
    rows = store.rows("reschedule_auth")
    entry: dict[str, Any] = {
        "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1,
        "status": "待使用",
        "pending": True,
        "abnormal": False,
        "回执编号": next_receipt_no(voyage),
        "航次编号": voyage_ref(voyage),
        "承租方": charterer,
        "办理人": agent,
        "授权类型": auth_type or "临时改期（一次）",
        "改期至": authorized_departure,
        "授权时刻": issued_at or now_text(),
        "签认序": sign_sequence(voyage),
        "接续方": "",
        "备注说明": remark or f"仅覆盖航次 {voyage_ref(voyage)} 的一次推迟离港",
    }
    rows.append(entry)
    return entry


class RescheduleAuthService(BaseModuleService):
    MODULE = "reschedule_auth"
    ENTITY = "改期授权回执"
    OPERATION_TERM = "签发改期授权"
    LIST_FIELDS = [
        "回执编号", "航次编号", "承租方", "办理人", "授权类型",
        "改期至", "授权时刻", "接续方", "备注说明",
    ]
    REQUIRED_FIELDS = ["航次编号", "承租方", "办理人"]
    STATUS_ORDER = ["待签认", "待使用", "已使用", "未办妥", "已失效"]
    ACTION_RULES = {
        "签发改期授权": "待使用",
        "撤回授权": "已失效",
        "转接授权": "待使用",
    }
    NEGATIVE_ACTIONS = []

    def create_entry(
        self, values: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, list[str]] | tuple[dict[str, Any] | None, str]:
        entry, missing = super().create_entry(values)
        if entry is None:
            return None, missing

        voyage = find_voyage_by_ref(values.get("航次编号", ""))
        if voyage is None:
            return None, f"改期授权登记失败：航次 {values.get('航次编号', '')} 不存在"
        entry["航次编号"] = voyage_ref(voyage)
        if not str(entry.get("回执编号") or "").strip():
            entry["回执编号"] = next_receipt_no(voyage)
        if not str(entry.get("授权类型") or "").strip():
            entry["授权类型"] = "临时改期（一次）"
        if not str(entry.get("授权时刻") or "").strip():
            entry["授权时刻"] = now_text()
        return entry, []

    def run_action(
        self,
        entry_id: int,
        action: str,
        *,
        values: dict[str, Any] | None = None,
        operator: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        values = values or {}
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"

        if action == "签发改期授权":
            return self._sign(entry, values)
        if action == "撤回授权":
            return self._revoke(entry, values)
        if action == "转接授权":
            return self._transfer(entry, values, operator)
        return super().run_action(entry_id, action, values=values, operator=operator)

    def _sign(
        self, entry: dict[str, Any], values: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, str]:
        if entry.get("status") != "待签认":
            return None, (
                f"回执 {entry.get('回执编号', '')} 当前状态为「{entry.get('status', '')}」，"
                "只有待签认的回执可以签发"
            )

        voyage = find_voyage_by_ref(entry.get("航次编号", ""))
        if voyage is None:
            return None, f"签发改期授权失败：航次 {entry.get('航次编号', '')} 不存在"
        if voyage.get("status") not in ("已签认", "待签认"):
            return None, (
                f"签发改期授权失败：航次 {voyage_ref(voyage)} 当前状态为"
                f"「{voyage.get('status', '')}」，只有已签认航次可签发改期授权"
            )

        charterer = current_charterer_for_voyage(voyage)
        if charterer != str(entry.get("承租方", "")):
            return None, (
                f"权限归属不符：航次 {voyage_ref(voyage)} 当前承租方为"
                f"「{charterer or '无'}」，回执承租方为「{entry.get('承租方', '')}」，不能签发"
            )

        departure = str(
            values.get("改期至") or entry.get("改期至") or ""
        ).strip()
        if not departure:
            return None, "签发改期授权失败：必须写明「改期至」，授权只覆盖这一次明确的推迟时间"
        entry["改期至"] = departure
        entry["授权时刻"] = str(values.get("授权时刻") or entry.get("授权时刻") or now_text())
        entry["status"] = "待使用"
        entry["pending"] = True
        entry["abnormal"] = False
        _append_remark(
            entry,
            f"已由承租方 {entry.get('承租方', '')} 签发给 {entry.get('办理人', '')}，"
            f"仅限将航次 {voyage_ref(voyage)} 推迟至 {departure} 一次",
        )
        return entry, (
            f"改期授权回执 {entry.get('回执编号', '')} 已签发：办理人 {entry.get('办理人', '')}，"
            f"仅覆盖航次 {voyage_ref(voyage)} 改期至 {departure} 的这一次推迟离港"
        )

    def _revoke(
        self, entry: dict[str, Any], values: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, str]:
        if entry.get("status") not in ("待签认", "待使用"):
            return None, (
                f"回执 {entry.get('回执编号', '')} 当前状态为「{entry.get('status', '')}」，"
                "已办结的回执不能撤回"
            )
        entry["status"] = "已失效"
        entry["pending"] = False
        entry["abnormal"] = False
        successor = str(values.get("接续方") or "").strip()
        if successor:
            entry["接续方"] = successor
        _append_remark(entry, str(values.get("撤回原因") or "承租方撤回改期授权"))
        return entry, f"改期授权回执 {entry.get('回执编号', '')} 已撤回"

    def _transfer(
        self,
        entry: dict[str, Any],
        values: dict[str, Any],
        operator: str | None,
    ) -> tuple[dict[str, Any] | None, str]:
        if entry.get("status") not in ("待签认", "待使用"):
            return None, (
                f"回执 {entry.get('回执编号', '')} 当前状态为「{entry.get('status', '')}」，"
                "不能转接"
            )
        new_agent = str(
            values.get("新办理人") or values.get("办理人") or operator or ""
        ).strip()
        if not new_agent:
            return None, "转接授权失败：必须提供「新办理人」"
        old_agent = str(entry.get("办理人", ""))
        if new_agent == old_agent:
            return None, "转接授权失败：新办理人与当前办理人相同"

        entry["办理人"] = new_agent
        entry["接续方"] = new_agent
        # 转接只改变权限归属，不改变「待签认/待使用」状态与原改期范围。
        entry["pending"] = entry.get("status") != "已失效"
        _append_remark(
            entry,
            f"临时代理权限转接：{old_agent or '未指定'} → {new_agent}，"
            "改期范围不变（仍只覆盖本次明确允许的推迟）",
        )
        return entry, (
            f"改期授权回执 {entry.get('回执编号', '')} 已转接给 {new_agent}，"
            "原授权范围不变"
        )
