"""改期授权与承租方换约/代理交接的冲突控制测试。

覆盖场景：已签认航次跨续租换约时刻，原承租方批给甲的临时改期与新承租方
给乙的授权同时指向同一航次；受控核对改期权限归属，已办妥的改期保留原授权，
未办妥的申请写清接续方。
"""
from __future__ import annotations

import itertools

from app.services.charter import CharterService
from app.services.vessel import VesselService
from app.services.voyage import VoyageService
from app.store import store

_seq = itertools.count(1)


def _new_scenario(charterer="远洋一期", agent="甲"):
    """建一条已签认航次及其已签认租船合约。"""
    n = next(_seq)
    vessel_svc = VesselService()
    vessel, _ = vessel_svc.create_entry({
        "船名": f"换约测试船{n}", "总吨位": "30000", "载重吨": "50000",
    })
    vessel_svc.run_action(vessel["id"], "确认档案")

    voyage_svc = VoyageService()
    voyage, msg = voyage_svc.create_entry({
        "船舶编号": vessel["id"],
        "航线编号": 3,
        "计划离港": "2026-12-05",
    })
    assert voyage is not None, msg

    charter_svc = CharterService()
    charter, msg = charter_svc.create_entry({
        "租用船舶": vessel["船名"], "承租方": charterer, "日租金": "8000",
    })
    assert charter is not None, msg
    charter_svc.run_action(charter["id"], "签认合约")
    voyage_svc.run_action(voyage["id"], "签认航次")
    return voyage_svc, charter_svc, charter, voyage


def _issue(charter_svc, charter, voyage, *, agent, departure="2026-12-08"):
    result, msg = charter_svc.run_action(
        charter["id"], "签发改期授权",
        values={"航次编号": voyage["航次编号"], "办理人": agent, "改期至": departure},
    )
    assert result is not None, msg
    receipt = store.rows("reschedule_auth")[-1]
    return receipt


def _receipts(voyage):
    return [
        row for row in store.rows("reschedule_auth")
        if str(row.get("航次编号")) == str(voyage["航次编号"])
    ]


class TestV16SeedScenario:
    def test_seeded_conflict_is_visible(self):
        voyage = store.find("voyage", 16)
        assert voyage and voyage["航次编号"] == "V16"
        receipts = {
            row["回执编号"]: row for row in store.rows("reschedule_auth")
            if row.get("航次编号") == "V16"
        }
        assert receipts["RA-V16-001"]["status"] == "待使用"
        assert receipts["RA-V16-001"]["承租方"] == "远洋一期"
        assert receipts["RA-V16-001"]["办理人"] == "甲"
        assert receipts["RA-V16-002"]["status"] == "待使用"
        assert receipts["RA-V16-002"]["办理人"] == "乙"

    def test_old_charterer_agent_cannot_postpone_with_superseded_receipt(self):
        service = VoyageService()
        result, msg = service.run_action(
            16, "推迟离港",
            values={"回执编号": "RA-V16-001", "新离港时间": "2026-12-08"},
            operator="甲",
        )
        assert result is None
        assert "权限" in msg
        old = store.find("reschedule_auth", 16)
        assert old["status"] == "未办妥"
        assert old["接续方"] == "远洋二期"

    def test_new_charterer_agent_can_postpone(self):
        service = VoyageService()
        result, msg = service.run_action(
            16, "推迟离港",
            values={"回执编号": "RA-V16-002", "新离港时间": "2026-12-09"},
            operator="乙",
        )
        assert result is not None, msg
        assert store.find("reschedule_auth", 17)["status"] == "已使用"
        voyage = store.find("voyage", 16)
        assert voyage["改期回执"] == "RA-V16-002"
        assert voyage["计划离港"] == "2026-12-09"


class TestChartererSwitch:
    def test_switch_invalidates_pending_and_marks_successor(self):
        _, charter_svc, charter, voyage = _new_scenario()
        receipt = _issue(charter_svc, charter, voyage, agent="甲")

        entry, msg = charter_svc.run_action(
            charter["id"], "续租换约",
            values={"新承租方": "远洋二期", "换约时刻": "2026-11-28 09:00"},
        )
        assert entry is not None, msg
        assert receipt["status"] == "未办妥"
        assert receipt["接续方"] == "远洋二期"
        assert entry["原承租方"] == "远洋一期"
        assert entry["承租方"] == "远洋二期"

    def test_new_charterer_issues_and_agent_uses_receipt(self):
        voyage_svc, charter_svc, charter, voyage = _new_scenario()
        old = _issue(charter_svc, charter, voyage, agent="甲", departure="2026-12-08")

        charter_svc.run_action(
            charter["id"], "续租换约", values={"新承租方": "远洋二期"},
        )
        new = _issue(charter_svc, charter, voyage, agent="乙", departure="2026-12-09")

        # 甲拿旧回执：权限已不归原承租方
        result, msg = voyage_svc.run_action(
            voyage["id"], "推迟离港",
            values={"回执编号": old["回执编号"], "新离港时间": old["改期至"]},
            operator="甲",
        )
        assert result is None, msg
        assert old["status"] == "未办妥"

        # 乙拿新回执：办妥，航次回到待签认并记录回执
        result, msg = voyage_svc.run_action(
            voyage["id"], "推迟离港",
            values={"回执编号": new["回执编号"], "新离港时间": new["改期至"]},
            operator="乙",
        )
        assert result is not None, msg
        assert new["status"] == "已使用"
        assert new["办妥航次"] == voyage["航次编号"]
        assert voyage["计划离港"] == "2026-12-09"
        assert voyage["改期回执"] == new["回执编号"]
        assert voyage["status"] == "待签认"

    def test_used_reschedule_keeps_original_authorization(self):
        voyage_svc, charter_svc, charter, voyage = _new_scenario()
        receipt = _issue(charter_svc, charter, voyage, agent="甲", departure="2026-12-08")
        result, msg = voyage_svc.run_action(
            voyage["id"], "推迟离港",
            values={"回执编号": receipt["回执编号"], "新离港时间": "2026-12-08"},
            operator="甲",
        )
        assert result is not None, msg
        assert receipt["status"] == "已使用"
        assert receipt["承租方"] == "远洋一期"
        assert receipt["办理人"] == "甲"

        # 换约后已办妥的回执原样保留，不被作废
        charter_svc.run_action(charter["id"], "续租换约", values={"新承租方": "远洋二期"})
        assert receipt["status"] == "已使用"
        assert receipt["承租方"] == "远洋一期"
        assert voyage["改期回执"] == receipt["回执编号"]

    def test_conflicting_second_postpone_blocked(self):
        voyage_svc, charter_svc, charter, voyage = _new_scenario()
        first = _issue(charter_svc, charter, voyage, agent="甲", departure="2026-12-08")
        second = _issue(charter_svc, charter, voyage, agent="乙", departure="2026-12-10")

        ok, msg = voyage_svc.run_action(
            voyage["id"], "推迟离港",
            values={"回执编号": first["回执编号"], "新离港时间": "2026-12-08"},
            operator="甲",
        )
        assert ok is not None, msg

        blocked, msg = voyage_svc.run_action(
            voyage["id"], "推迟离港",
            values={"回执编号": second["回执编号"], "新离港时间": "2026-12-10"},
            operator="乙",
        )
        assert blocked is None, "同一航次不能各办成一次相互冲突的推迟"
        assert second["status"] == "未办妥"
        assert second["接续方"] == "甲"
        assert voyage["计划离港"] == "2026-12-08"

    def test_receipt_only_covers_authorized_departure(self):
        voyage_svc, charter_svc, charter, voyage = _new_scenario()
        receipt = _issue(charter_svc, charter, voyage, agent="甲", departure="2026-12-08")
        result, msg = voyage_svc.run_action(
            voyage["id"], "推迟离港",
            values={"回执编号": receipt["回执编号"], "新离港时间": "2026-12-20"},
            operator="甲",
        )
        assert result is None, msg
        assert "授权范围" in msg or "只允许" in msg
        assert receipt["status"] == "待使用"

    def test_agent_mismatch_cannot_act(self):
        voyage_svc, charter_svc, charter, voyage = _new_scenario()
        receipt = _issue(charter_svc, charter, voyage, agent="甲", departure="2026-12-08")
        result, msg = voyage_svc.run_action(
            voyage["id"], "推迟离港",
            values={"回执编号": receipt["回执编号"], "新离港时间": "2026-12-08"},
            operator="乙",
        )
        assert result is None
        assert "办理人" in msg

    def test_receipt_must_still_link_to_voyage(self):
        voyage_svc, charter_svc, charter, voyage = _new_scenario()
        receipt = _issue(charter_svc, charter, voyage, agent="甲", departure="2026-12-08")
        receipt["航次编号"] = "V其他"
        result, msg = voyage_svc.run_action(
            voyage["id"], "推迟离港",
            values={"回执编号": receipt["回执编号"], "新离港时间": "2026-12-08"},
            operator="甲",
        )
        assert result is None
        assert "不一致" in msg or "关联" in msg


class TestAgentHandover:
    def test_handover_moves_pending_receipt_to_new_agent(self):
        voyage_svc, charter_svc, charter, voyage = _new_scenario()
        receipt = _issue(charter_svc, charter, voyage, agent="甲", departure="2026-12-08")

        entry, msg = charter_svc.run_action(
            charter["id"], "代理交接", values={"新代理": "丙", "航次编号": voyage["航次编号"]},
        )
        assert entry is not None, msg
        assert receipt["办理人"] == "丙"
        assert receipt["原办理人"] == "甲"
        assert receipt["status"] == "待使用"

        # 原办理人不能再办
        result, _ = voyage_svc.run_action(
            voyage["id"], "推迟离港",
            values={"回执编号": receipt["回执编号"], "新离港时间": "2026-12-08"},
            operator="甲",
        )
        assert result is None

        # 接续代理可以办
        result, msg = voyage_svc.run_action(
            voyage["id"], "推迟离港",
            values={"回执编号": receipt["回执编号"], "新离港时间": "2026-12-08"},
            operator="丙",
        )
        assert result is not None, msg

    def test_handover_does_not_change_scope(self):
        voyage_svc, charter_svc, charter, voyage = _new_scenario()
        receipt = _issue(charter_svc, charter, voyage, agent="甲", departure="2026-12-08")
        charter_svc.run_action(
            charter["id"], "代理交接", values={"新代理": "丙", "航次编号": voyage["航次编号"]},
        )
        result, msg = voyage_svc.run_action(
            voyage["id"], "推迟离港",
            values={"回执编号": receipt["回执编号"], "新离港时间": "2026-12-18"},
            operator="丙",
        )
        assert result is None, msg


class TestPostponeThenSwitch:
    """甲先点击推迟离港办妥，之后才切换承租方，乙再发新的改期。"""

    def test_completed_reschedule_survives_switch_and_blocks_conflict(self):
        voyage_svc, charter_svc, charter, voyage = _new_scenario()
        first = _issue(charter_svc, charter, voyage, agent="甲", departure="2026-12-08")
        result, msg = voyage_svc.run_action(
            voyage["id"], "推迟离港",
            values={"回执编号": first["回执编号"], "新离港时间": "2026-12-08"},
            operator="甲",
        )
        assert result is not None, msg
        assert first["status"] == "已使用"

        # 换约：已办妥的回执保留原授权，不改写承租方与办理人。
        entry, msg = charter_svc.run_action(
            charter["id"], "续租换约", values={"新承租方": "远洋二期"},
        )
        assert entry is not None, msg
        assert first["status"] == "已使用"
        assert first["承租方"] == "远洋一期"
        assert first["办理人"] == "甲"
        assert voyage["改期回执"] == first["回执编号"]

        # 新承租方给乙签发新的改期，但同一签认窗口内不能再办成一次冲突推迟。
        second = _issue(charter_svc, charter, voyage, agent="乙", departure="2026-12-09")
        blocked, msg = voyage_svc.run_action(
            voyage["id"], "推迟离港",
            values={"回执编号": second["回执编号"], "新离港时间": "2026-12-09"},
            operator="乙",
        )
        assert blocked is None, "甲乙不能在同一航次上各办成一次相互冲突的推迟"
        assert second["status"] == "未办妥"
        assert second["接续方"] == "甲"
        assert voyage["计划离港"] == "2026-12-08"
        assert first["status"] == "已使用"


class TestConcurrency:
    def test_two_agents_cannot_both_succeed(self):
        import threading

        voyage_svc, charter_svc, charter, voyage = _new_scenario()
        first = _issue(charter_svc, charter, voyage, agent="甲", departure="2026-12-08")
        second = _issue(charter_svc, charter, voyage, agent="乙", departure="2026-12-11")
        results = []

        def attempt(receipt, agent):
            result, msg = voyage_svc.run_action(
                voyage["id"], "推迟离港",
                values={"回执编号": receipt["回执编号"], "新离港时间": receipt["改期至"]},
                operator=agent,
            )
            results.append((result is not None, msg))

        threads = [
            threading.Thread(target=attempt, args=(first, "甲")),
            threading.Thread(target=attempt, args=(second, "乙")),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert sum(1 for ok, _ in results if ok) == 1, results
        used = [r for r in (first, second) if r["status"] == "已使用"]
        assert len(used) == 1


class TestRescheduleAuthModule:
    def test_module_registered_and_lists_by_voyage(self):
        from app.services import service_for

        service = service_for("reschedule_auth")
        assert service is not None
        rows, total = service.list_entries(filters={"航次编号": "V16"})
        assert total == 2
        assert {row["回执编号"] for row in rows} == {"RA-V16-001", "RA-V16-002"}

    def test_issue_requires_explicit_departure(self):
        voyage_svc, charter_svc, charter, voyage = _new_scenario()
        result, msg = charter_svc.run_action(
            charter["id"], "签发改期授权",
            values={"航次编号": voyage["航次编号"], "办理人": "甲"},
        )
        assert result is None
        assert "改期至" in msg

    def test_handover_then_issue_must_use_handed_over_agent(self):
        voyage_svc, charter_svc, charter, voyage = _new_scenario()
        entry, msg = charter_svc.run_action(
            charter["id"], "代理交接", values={"新代理": "丙", "航次编号": voyage["航次编号"]},
        )
        assert entry is not None, msg

        blocked, msg = charter_svc.run_action(
            charter["id"], "签发改期授权",
            values={"航次编号": voyage["航次编号"], "办理人": "丁", "改期至": "2026-12-08"},
        )
        assert blocked is None
        assert "临时代理" in msg

        ok, msg = charter_svc.run_action(
            charter["id"], "签发改期授权",
            values={"航次编号": voyage["航次编号"], "办理人": "丙", "改期至": "2026-12-08"},
        )
        assert ok is not None, msg

    def test_handover_does_not_revive_unfulfilled_receipts_across_switch(self):
        voyage_svc, charter_svc, charter, voyage = _new_scenario()
        old = _issue(charter_svc, charter, voyage, agent="甲", departure="2026-12-08")
        charter_svc.run_action(charter["id"], "续租换约", values={"新承租方": "远洋二期"})
        assert old["status"] == "未办妥"

        entry, msg = charter_svc.run_action(
            charter["id"], "代理交接",
            values={"新代理": "丙", "航次编号": voyage["航次编号"]},
        )
        assert entry is not None, msg
        # 未办妥的旧授权不随代理交接恢复，也不会被转给新代理。
        assert old["status"] == "未办妥"
        assert old["办理人"] == "甲"
        assert old["接续方"] == "远洋二期"

    def test_new_signing_window_allows_next_reschedule(self):
        voyage_svc, charter_svc, charter, voyage = _new_scenario()
        first = _issue(charter_svc, charter, voyage, agent="甲", departure="2026-12-08")
        result, msg = voyage_svc.run_action(
            voyage["id"], "推迟离港",
            values={"回执编号": first["回执编号"], "新离港时间": "2026-12-08"},
            operator="甲",
        )
        assert result is not None, msg

        # 推迟后航次转待签认；重新签认后开启新的改期窗口。
        assert voyage["status"] == "待签认"
        assert voyage_svc.run_action(voyage["id"], "签认航次")[0] is not None
        second = _issue(charter_svc, charter, voyage, agent="甲", departure="2026-12-12")
        result, msg = voyage_svc.run_action(
            voyage["id"], "推迟离港",
            values={"回执编号": second["回执编号"], "新离港时间": "2026-12-12"},
            operator="甲",
        )
        assert result is not None, msg
        assert voyage["计划离港"] == "2026-12-12"

    def test_pending_resign_blocks_second_conflicting_postpone(self):
        voyage_svc, charter_svc, charter, voyage = _new_scenario()
        first = _issue(charter_svc, charter, voyage, agent="甲", departure="2026-12-08")
        second = _issue(charter_svc, charter, voyage, agent="甲", departure="2026-12-10")
        assert voyage_svc.run_action(
            voyage["id"], "推迟离港",
            values={"回执编号": first["回执编号"], "新离港时间": "2026-12-08"},
            operator="甲",
        )[0] is not None
        # 尚未重新签认：不能在同一窗口里再办一次冲突推迟。
        blocked, msg = voyage_svc.run_action(
            voyage["id"], "推迟离港",
            values={"回执编号": second["回执编号"], "新离港时间": "2026-12-10"},
            operator="甲",
        )
        assert blocked is None
        assert "未办妥" in msg or "冲突" in msg
        assert voyage["计划离港"] == "2026-12-08"

    def test_same_window_sibling_receipt_marked_unfulfilled(self):
        voyage_svc, charter_svc, charter, voyage = _new_scenario()
        first = _issue(charter_svc, charter, voyage, agent="甲", departure="2026-12-08")
        sibling = _issue(charter_svc, charter, voyage, agent="乙", departure="2026-12-11")

        result, msg = voyage_svc.run_action(
            voyage["id"], "推迟离港",
            values={"回执编号": first["回执编号"], "新离港时间": "2026-12-08"},
            operator="甲",
        )
        assert result is not None, msg
        assert sibling["status"] == "未办妥"
        assert sibling["接续方"] == "甲"
        assert "未办妥" in sibling["备注说明"]

    def test_no_receipt_cannot_postpone(self):
        voyage_svc, _, _, voyage = _new_scenario()
        result, msg = voyage_svc.run_action(
            voyage["id"], "推迟离港",
            values={"新离港时间": "2026-12-08"},
            operator="甲",
        )
        assert result is None
        assert "改期授权" in msg

    def test_draft_voyage_cannot_postpone(self):
        voyage_svc, charter_svc, charter, voyage = _new_scenario()
        receipt = _issue(charter_svc, charter, voyage, agent="甲")
        # 伪造回执关联到未签认航次
        other, msg = voyage_svc.create_entry({
            "船舶编号": voyage["船舶编号"], "航线编号": 3, "计划离港": "2026-12-20",
        })
        assert other is not None, msg
        receipt["航次编号"] = other["航次编号"]
        result, msg = voyage_svc.run_action(
            other["id"], "推迟离港",
            values={"回执编号": receipt["回执编号"], "新离港时间": "2026-12-08"},
            operator="甲",
        )
        assert result is None
        assert "已签认" in msg
