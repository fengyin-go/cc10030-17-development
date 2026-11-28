"""租船合约领域服务：跨模块业务链路（合约→航次）与租期内的权限交接。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.reschedule_auth import (
    current_charterer_for_voyage,
    invalidate_pending_receipts,
    issue_receipt,
    now_text,
    receipts_for_voyage,
    voyage_matches_vessel,
    voyage_ref,
)
from app.store import store


def _signed_voyages_for_vessel(vessel_name: str) -> list[dict[str, Any]]:
    """该船舶下已签认（含推迟后待重新签认）的航次。

    草稿航次尚未形成可改期的承诺，已完成航次不再改期；待签认是推迟离港
    之后的中间状态，改期权限链仍要随之交接，否则换约时会漏掉该航次。
    """
    return [
        row for row in store.rows("voyage")
        if voyage_matches_vessel(row, vessel_name)
        and row.get("status") in ("已签认", "待签认")
    ]


def _pick(values: dict[str, Any], *keys: str) -> str:
    for key in keys:
        text = str(values.get(key) or "").strip()
        if text:
            return text
    return ""


class CharterService(BaseModuleService):
    MODULE = "charter"
    ENTITY = "合约单"
    OPERATION_TERM = "签认合约"
    LIST_FIELDS = [
        "租用船舶", "承租方", "日租金", "起租日期", "退租日期",
        "航区限制", "合约状态", "原承租方", "临时代理", "换约时刻", "备注说明",
    ]
    REQUIRED_FIELDS = ["租用船舶", "承租方", "日租金"]
    STATUS_ORDER = ["草稿", "待签认", "已签认", "已终止"]
    ACTION_RULES = {
        "签认合约": "已签认",
        "调整条款": "待签认",
        "终止合约": "已终止",
        "续租换约": "已签认",
        "代理交接": "已签认",
        "签发改期授权": "已签认",
    }
    NEGATIVE_ACTIONS = []

    # 改期流程相关的动作由本服务单独处理，其余仍走通用状态流转。
    PERMISSION_ACTIONS = ("续租换约", "代理交接", "签发改期授权")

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

        if action in self.PERMISSION_ACTIONS:
            if entry is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            if entry.get("status") == "已终止":
                return None, f"合约已终止，不能办理「{action}」"
            if entry.get("status") != "已签认":
                return None, (
                    f"办理「{action}」失败：合约当前状态为「{entry.get('status', '')}」，"
                    "只有已签认合约可以交接改期权限"
                )
            if action == "续租换约":
                return self._renew(entry, values, operator)
            if action == "代理交接":
                return self._handover_agent(entry, values, operator)
            return self._issue_authorization(entry, values, operator)

        # 终止合约时级联检查：该船舶是否有进行中航次
        if action == "终止合约" and entry is not None:
            vessel_name = entry.get("租用船舶", "")
            for voyage_row in store.rows("voyage"):
                if voyage_matches_vessel(voyage_row, vessel_name):
                    if voyage_row.get("status") not in ("已完成",):
                        return None, f"终止合约失败：船舶 {vessel_name} 存在未完成航次 {voyage_row.get('id', '')}"
            # 合约终止后，尚未办理的改期授权全部作废
            invalidate_pending_receipts(
                _signed_voyages_for_vessel(vessel_name),
                charterer=str(entry.get("承租方", "")),
                successor="",
                reason="租船合约终止，改期授权作废",
            )
        return super().run_action(entry_id, action, values=values, operator=operator)

    def _renew(
        self,
        entry: dict[str, Any],
        values: dict[str, Any],
        operator: str | None,
    ) -> tuple[dict[str, Any] | None, str]:
        """续租换约：承租方在续租时刻切换，原承租方未办理的改期授权转给接续方。"""
        vessel_name = str(entry.get("租用船舶", ""))
        old_charterer = str(entry.get("承租方", ""))
        new_charterer = _pick(values, "新承租方", "承租方")
        if not new_charterer:
            return None, "续租换约失败：必须提供「新承租方」"
        if new_charterer == old_charterer:
            return None, f"续租换约失败：新承租方与现承租方相同（{old_charterer}）"

        voyages = _signed_voyages_for_vessel(vessel_name)
        entry["原承租方"] = old_charterer
        entry["承租方"] = new_charterer
        entry["换约时刻"] = str(values.get("换约时刻") or now_text())
        entry["临时代理"] = ""
        for key in ("日租金", "起租日期", "退租日期", "航区限制"):
            text = str(values.get(key) or "").strip()
            if text:
                entry[key] = text
        entry["status"] = "已签认"
        entry["pending"] = False
        entry["abnormal"] = False
        entry.setdefault("备注说明", "")
        entry["备注说明"] = (
            f"{entry.get('备注说明') or ''}；{entry['换约时刻']} 续租换约："
            f"{old_charterer} → {new_charterer}".lstrip("；")
        )

        changed = invalidate_pending_receipts(
            voyages,
            charterer=old_charterer,
            successor=new_charterer,
            reason=f"续租换约：{old_charterer} 的临时改期授权随换约失效，等待 {new_charterer} 重新签发",
        )
        entry["换约作废回执"] = "、".join(changed)

        detail = f"，作废未办理回执 {len(changed)} 张" if changed else "，无未办理回执"
        return entry, (
            f"续租换约完成：航次 {', '.join(voyage_ref(v) for v in voyages) or '无'}"
            f"的承租方由 {old_charterer} 变更为 {new_charterer}{detail}"
        )

    def _handover_agent(
        self,
        entry: dict[str, Any],
        values: dict[str, Any],
        operator: str | None,
    ) -> tuple[dict[str, Any] | None, str]:
        """代理交接：给已签认航次指定临时代理，并把该承租方未办理的回执转过去。"""
        vessel_name = str(entry.get("租用船舶", ""))
        charterer = str(entry.get("承租方", ""))
        new_agent = _pick(values, "新代理", "临时代理", "代理人员", "办理人") or operator or ""
        if not new_agent:
            return None, "代理交接失败：必须提供「新代理」"

        voyages = _signed_voyages_for_vessel(vessel_name)
        voyage_no = _pick(values, "航次编号", "航次")
        if voyage_no:
            voyages = [v for v in voyages if voyage_ref(v) == voyage_no]
            if not voyages:
                return None, f"代理交接失败：船舶 {vessel_name} 没有已签认航次 {voyage_no}"

        # 交接只发生在当前承租方的授权链内：承租方会随续租换约变更，
        # 不能把上一任承租方的申请交给新承租方的代理。
        owner = ""
        for voyage in voyages:
            voyage_owner = current_charterer_for_voyage(voyage)
            if owner and voyage_owner != owner:
                return None, (
                    f"代理交接失败：所选航次的当前承租方不一致（{owner} / {voyage_owner or '无'}），"
                    "请按航次分别交接"
                )
            owner = voyage_owner
        if owner and owner != charterer:
            return None, (
                f"代理交接失败：航次当前改期权限属于「{owner}」，"
                f"合约承租方仍为「{charterer}」，请先办理续租换约"
            )

        old_agent = str(entry.get("临时代理") or "").strip()
        entry["临时代理"] = new_agent
        entry["代理交接时刻"] = str(values.get("交接时刻") or now_text())
        entry["status"] = "已签认"
        entry["pending"] = False
        entry["abnormal"] = False
        entry.setdefault("备注说明", "")
        entry["备注说明"] = (
            f"{entry.get('备注说明') or ''}；{entry['代理交接时刻']} 临时代理权限"
            f"{old_agent or '（无）'} → {new_agent}".lstrip("；")
        )

        transferred: list[str] = []
        for voyage in voyages:
            for receipt in receipts_for_voyage(voyage):
                if receipt.get("status") not in ("待签认", "待使用"):
                    continue
                if str(receipt.get("承租方", "")) != charterer:
                    # 非当前承租方的回执仍归原承租方，不随代理交接转移。
                    continue
                previous = str(receipt.get("办理人", ""))
                if previous == new_agent:
                    continue
                receipt["原办理人"] = previous
                receipt["办理人"] = new_agent
                receipt["接续方"] = new_agent
                receipt["办理人变更时刻"] = entry["代理交接时刻"]
                receipt.setdefault("备注说明", "")
                receipt["备注说明"] = (
                    f"{receipt.get('备注说明') or ''}；临时代理交接："
                    f"{previous or '未指定'} → {new_agent}".lstrip("；")
                )
                transferred.append(str(receipt.get("回执编号", "")))

        detail = f"，转接回执 {', '.join(transferred)}" if transferred else "，无可转接回执"
        return entry, (
            f"代理交接完成：航次 {', '.join(voyage_ref(v) for v in voyages) or '无'} 的"
            f"临时代理为 {new_agent}，授权范围不变{detail}"
        )

    def _issue_authorization(
        self,
        entry: dict[str, Any],
        values: dict[str, Any],
        operator: str | None,
    ) -> tuple[dict[str, Any] | None, str]:
        """承租方签发改期授权回执：只覆盖指定航次、指定的一次推迟时间。"""
        vessel_name = str(entry.get("租用船舶", ""))
        charterer = str(entry.get("承租方", ""))
        voyage_no = _pick(values, "航次编号", "航次")
        if not voyage_no:
            return None, "签发改期授权失败：必须提供「航次编号」"

        voyage = None
        for candidate in _signed_voyages_for_vessel(vessel_name):
            if voyage_ref(candidate) == voyage_no or str(candidate.get("id", "")) == voyage_no:
                voyage = candidate
                break
        if voyage is None:
            return None, (
                f"签发改期授权失败：船舶 {vessel_name} 没有已签认航次 {voyage_no}，"
                "改期授权只适用于已签认航次"
            )

        current = current_charterer_for_voyage(voyage)
        if current != charterer:
            return None, (
                f"签发改期授权失败：航次 {voyage_ref(voyage)} 当前改期权限属于"
                f"「{current or '无'}」，合约承租方「{charterer}」无权签发"
            )

        agent = _pick(values, "办理人", "新代理", "代理人员") or str(entry.get("临时代理") or "")
        if not agent:
            return None, "签发改期授权失败：必须指定「办理人」"
        temporary_agent = str(entry.get("临时代理") or "").strip()
        if temporary_agent and agent != temporary_agent:
            return None, (
                f"签发改期授权失败：合约已把临时代理权限交接给「{temporary_agent}」，"
                f"不能再授权给「{agent}」"
            )
        departure = _pick(values, "改期至", "新离港时间", "计划离港")
        if not departure:
            return None, "签发改期授权失败：必须写明「改期至」，授权只覆盖这一次明确的推迟"

        receipt = issue_receipt(
            voyage=voyage,
            charterer=charterer,
            agent=agent,
            authorized_departure=departure,
            auth_type="临时改期（一次）",
            issued_at=str(values.get("授权时刻") or now_text()),
            remark=str(values.get("备注说明") or ""),
        )

        # 未办妥的历史申请写清接续方：同一航次上由本次新授权的办理人接续。
        for row in receipts_for_voyage(voyage):
            if row is receipt or row.get("status") != "未办妥":
                continue
            if str(row.get("承租方", "")) == charterer:
                row["接续方"] = agent

        entry["status"] = "已签认"
        entry["pending"] = False
        entry["abnormal"] = False
        return entry, (
            f"改期授权回执 {receipt['回执编号']} 已签发：承租方 {charterer} 授权 "
            f"{agent} 将航次 {voyage_ref(voyage)} 推迟至 {departure}，仅限一次"
        )
