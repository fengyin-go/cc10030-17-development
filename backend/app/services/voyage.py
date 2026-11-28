"""航次编排领域服务：跨模块业务链路（船舶+航线→航次、租船合约→航次、航次→货物/舱单）校验。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.cross_module import (
    charter_active_for_vessel,
    route_confirmed,
    vessel_confirmed,
)
from app.services.reschedule_auth import (
    RESCHEDULE_LOCK,
    current_charterer_for_voyage,
    find_receipt,
    mark_unfulfilled,
    now_text,
    receipt_linked_to_voyage,
    receipts_for_voyage,
    sign_sequence,
    voyage_ref,
)
from app.store import store


def _sign_no(value: Any) -> int:
    try:
        return int(str(value or "0"))
    except (TypeError, ValueError):
        return 0


class VoyageService(BaseModuleService):
    MODULE = "voyage"
    ENTITY = "航次"
    OPERATION_TERM = "签认航次"
    LIST_FIELDS = [
        "航次编号", "船舶编号", "航线编号", "计划离港", "计划到港",
        "实际离港", "实际到港", "航次状态", "当前承租方", "改期回执", "备注说明",
    ]
    REQUIRED_FIELDS = ["船舶编号", "航线编号", "计划离港"]
    STATUS_ORDER = ["草稿", "待签认", "已签认", "已完成"]
    ACTION_RULES = {
        "签认航次": "已签认",
        "推迟离港": "待签认",
        "标记完成": "已完成",
    }
    NEGATIVE_ACTIONS = []

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]] | tuple[dict[str, Any] | None, str]:
        # 基础必填校验
        entry, missing = super().create_entry(values)
        if entry is None:
            return None, missing

        # 跨模块校验：船舶必须已确认
        vessel_id = values.get("船舶编号", "")
        ok, msg = vessel_confirmed(vessel_id)
        if not ok:
            return None, f"创建航次失败：{msg}"

        # 跨模块校验：航线必须已确认
        route_id = values.get("航线编号", "")
        ok, msg = route_confirmed(route_id)
        if not ok:
            return None, f"创建航次失败：{msg}"

        # 跨模块校验：租船合约必须有效
        ok, msg = charter_active_for_vessel(vessel_id)
        if not ok:
            return None, f"创建航次失败：{msg}"

        if not str(entry.get("航次编号") or "").strip():
            entry["航次编号"] = f"V{entry['id']}"
        entry["当前承租方"] = current_charterer_for_voyage(entry)
        entry["改期回执"] = ""
        return entry, []

    def run_action(
        self,
        entry_id: int,
        action: str,
        *,
        values: dict[str, Any] | None = None,
        operator: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        if action == "推迟离港":
            return self._postpone(entry_id, values or {}, operator)
        if action == "签认航次":
            voyage = store.find(self.MODULE, entry_id)
            if voyage is None:
                return None, f"航次 {entry_id} 不存在或已归档"
            # 重新签认开启新的改期窗口：之前用过的回执不再构成冲突。
            voyage["签认序"] = str(int(voyage.get("签认序") or 0) + 1)
            voyage["当前承租方"] = current_charterer_for_voyage(voyage)

        # 标记完成时触发舱单待签发
        result, msg = super().run_action(entry_id, action, values=values, operator=operator)
        if result is not None and action == "标记完成":
            from app.services.cross_module import voyage_complete_triggers_manifest
            voyage = store.find("voyage", entry_id)
            if voyage and voyage_complete_triggers_manifest(entry_id):
                msg = "航次已完成，请关注舱单编制"
        return result, msg

    def _postpone(
        self,
        entry_id: int,
        values: dict[str, Any],
        operator: str | None,
    ) -> tuple[dict[str, Any] | None, str]:
        """推迟离港：必须持有仍关联本航次的待使用改期授权回执。

        权限归属按当前承租方核对；回执只覆盖当前明确允许的这一次改期。
        两个办理人不能在同一航次上各办成一次相互冲突的推迟。
        """
        voyage = store.find(self.MODULE, entry_id)
        if voyage is None:
            return None, f"航次 {entry_id} 不存在或已归档"

        ref = voyage_ref(voyage)
        # 待签认是推迟离港后的中间状态，仍属于本次已签认周期；草稿与已完成不能改期。
        if voyage.get("status") not in ("已签认", "待签认"):
            return None, (
                f"推迟离港失败：航次 {ref} 当前状态为「{voyage.get('status', '')}」，"
                "只有已签认航次可以凭改期授权推迟离港"
            )

        receipt_ref = str(
            values.get("回执编号") or values.get("改期回执") or ""
        ).strip()
        new_departure = str(
            values.get("新离港时间") or values.get("改期至") or ""
        ).strip()

        with RESCHEDULE_LOCK:
            receipt = find_receipt(receipt_ref) if receipt_ref else None
            if receipt_ref and receipt is None:
                return None, f"推迟离港失败：改期授权回执 {receipt_ref} 不存在"

            # 未指定回执时，按办理人取本航次可用的回执；仅当唯一时采用。
            if receipt is None:
                candidates = [
                    row for row in receipts_for_voyage(voyage)
                    if row.get("status") == "待使用"
                    and (not operator or str(row.get("办理人", "")) == operator)
                ]
                if len(candidates) == 1:
                    receipt = candidates[0]
                elif len(candidates) > 1:
                    return None, (
                        f"推迟离港失败：航次 {ref} 存在多张可用回执，请指定「回执编号」"
                    )
            if receipt is None:
                owner = current_charterer_for_voyage(voyage)
                return None, (
                    f"推迟离港失败：未找到仍关联航次 {ref} 的改期授权回执，"
                    f"当前改期权限属于「{owner or '无'}」，请先由承租方签发改期授权"
                )

            if not receipt_linked_to_voyage(receipt, voyage):
                return None, (
                    f"推迟离港失败：回执 {receipt.get('回执编号', '')} 关联的是航次"
                    f" {receipt.get('航次编号', '')}，与当前航次 {ref} 不一致"
                )
            if receipt.get("status") != "待使用":
                return None, (
                    f"推迟离港失败：回执 {receipt.get('回执编号', '')} 状态为"
                    f"「{receipt.get('status', '')}」，不能再次用于改期"
                )

            # 受控核对改期权限归属：回执承租方、办理人必须与当前承租方/本次办理人一致。
            owner = current_charterer_for_voyage(voyage)
            receipt_charterer = str(receipt.get("承租方", ""))
            if receipt_charterer != owner:
                mark_unfulfilled(
                    receipt,
                    successor=owner,
                    reason=f"权限归属变更：当前承租方为 {owner or '无'}，原回执承租方 {receipt_charterer} 已无权改期",
                )
                return None, (
                    f"推迟离港失败：回执 {receipt.get('回执编号', '')} 的权限属于"
                    f"「{receipt_charterer}」，航次 {ref} 当前改期权限已归属「{owner or '无'}」，"
                    "请由新承租方重新签发"
                )
            agent = str(receipt.get("办理人", ""))
            if operator and operator != agent:
                return None, (
                    f"推迟离港失败：回执 {receipt.get('回执编号', '')} 授权给办理人"
                    f"「{agent}」，与本次办理人「{operator}」不一致，不能代办"
                )

            authorized = str(receipt.get("改期至", "")).strip()
            if new_departure and authorized and new_departure != authorized:
                # 回执只覆盖明确允许的那一次改期，超出范围不得办理。
                return None, (
                    f"推迟离港失败：回执 {receipt.get('回执编号', '')} 只允许推迟至"
                    f" {authorized}，本次申请推迟至 {new_departure} 超出授权范围"
                )
            target_departure = authorized or new_departure
            if not target_departure:
                return None, "推迟离港失败：缺少新的计划离港时间"

            # 同一签认窗口内先办妥的改期构成既成事实：本窗口内不能再凭另一张
            # 回执办第二次相互冲突的推迟；跨窗口（重新签认后）不受影响。
            window = sign_sequence(voyage)
            for row in receipts_for_voyage(voyage):
                if row is receipt:
                    continue
                if row.get("status") != "已使用":
                    continue
                if _sign_no(row.get("签认序")) != _sign_no(window):
                    continue
                completed_agent = str(row.get("实际办理人") or row.get("办理人") or "")
                mark_unfulfilled(
                    receipt,
                    successor=completed_agent,
                    reason=(
                        f"同一航次在本次签认窗口已由 {completed_agent} 凭回执"
                        f" {row.get('回执编号', '')} 改期至 {row.get('改期至', '')}，"
                        "本申请未办妥，如需再次改期请重新签认航次"
                    ),
                )
                return None, (
                    f"推迟离港失败：航次 {ref} 在本次签认窗口已凭回执"
                    f" {row.get('回执编号', '')} 改期至 {row.get('改期至', '')}，"
                    f"不能再次办理相互冲突的推迟；申请已标记未办妥，接续方 {completed_agent}"
                )

            # 所有核对通过后再落状态：回执转已使用，航次回到待签认并记录本次改期。
            receipt["status"] = "已使用"
            receipt["pending"] = False
            receipt["abnormal"] = False
            receipt["使用时刻"] = now_text()
            if operator:
                receipt["实际办理人"] = operator
            receipt["办妥航次"] = ref

            # 同一窗口内其余仍未办妥的申请：写清由谁接续，避免继续被当作可用授权。
            for row in receipts_for_voyage(voyage):
                if row is receipt or row.get("status") != "待使用":
                    continue
                if _sign_no(row.get("签认序")) != _sign_no(window):
                    continue
                mark_unfulfilled(
                    row,
                    successor=agent,
                    reason=(
                        f"同一航次已由 {agent} 凭回执 {receipt.get('回执编号', '')} "
                        f"改期至 {target_departure}，本申请未办妥"
                    ),
                )

            old_departure = str(voyage.get("计划离港", ""))
            voyage["计划离港"] = target_departure
            voyage["改期回执"] = str(receipt.get("回执编号", ""))
            voyage["当前承租方"] = owner
            voyage["改期时刻"] = now_text()
            voyage["status"] = "待签认"
            voyage["pending"] = True
            voyage["abnormal"] = False
            voyage["备注说明"] = (
                f"{voyage.get('备注说明') or ''}；凭回执 {receipt.get('回执编号', '')} "
                f"由 {agent} 将计划离港 {old_departure or '—'} 改为 {target_departure}"
            ).lstrip("；")

            return voyage, (
                f"航次 {ref} 已推迟离港：计划离港由 {old_departure or '—'} 改为"
                f" {target_departure}，回执 {receipt.get('回执编号', '')} 已使用并保留原授权"
            )
