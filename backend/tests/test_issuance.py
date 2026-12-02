"""航行通告签发、临时委托与巡检路线协同的场景测试。

运行：cd backend && .venv/bin/python -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault(
    "WORKBENCH_DB",
    os.path.join(tempfile.mkdtemp(prefix="workbench-test-"), "test.sqlite3"),
)

from app.services import service_for  # noqa: E402
from app.store import store  # noqa: E402

DAY1 = "2026-12-15"
DAY2 = "2026-12-16"
DAY3 = "2026-12-17"


class IssuanceScenarioTest(unittest.TestCase):
    def setUp(self):
        store.reset()
        # 场景测试自带数据，清空种子行避免样例委托干扰授权判定。
        modules = ("notice", "delegation", "credential", "route", "reviewslot")
        with store.edit(*modules):
            for module in modules:
                store.rows(module).clear()
        self.notice = service_for("notice")
        self.delegation = service_for("delegation")
        self.route = service_for("route")
        self.slot = service_for("reviewslot")

    # ---- 数据准备 ----

    def add_delegation(self, no, unit, segments, start="2026-12-01", end="2026-12-31"):
        entry, missing = self.delegation.create_entry({
            "委托编号": no, "委托方": "A单位", "受托单位": unit,
            "委托航段": segments, "有效起始": start, "有效截止": end,
            "登记编号": no, "负责人": "值班员01", "附注": ""})
        self.assertEqual(missing, [])
        return entry

    def add_notice(self, no, unit, segments):
        entry, missing = self.notice.create_entry({
            "通告编号": no, "发布单位": unit, "覆盖航段": segments,
            "发布时间": "2026-12-02", "有效期限": "2026-12-31",
            "登记编号": no, "负责人": "值班员01", "附注": ""})
        self.assertEqual(missing, [])
        return entry

    def add_route(self, name, notice_no, segments):
        entry, missing = self.route.create_entry({
            "路线名称": name, "包含航段": segments, "巡检周期": "每周",
            "优先级": "一般", "依据通告": notice_no, "登记编号": name,
            "负责人": "调度员", "附注": ""})
        self.assertEqual(missing, [])
        return entry

    def add_slot(self, no, capacity="1"):
        entry, missing = self.slot.create_entry({
            "时段编号": no, "当班班次": "早班", "容量": capacity,
            "登记编号": no, "负责人": "值班员01", "附注": ""})
        self.assertEqual(missing, [])
        return entry

    def issue(self, notice_entry, day=DAY1):
        """提交并受理签发，返回受理结果（entry, message）。"""
        self.notice.run_action(notice_entry["id"], "提交签发")
        return self.notice.run_action(notice_entry["id"], "受理签发", remark=day)

    def credentials(self, notice_no, seg, status="当前有效"):
        return [row for row in store.rows("credential")
                if row.get("通告编号") == notice_no
                and row.get("航段") == seg
                and row.get("status") == status]

    # ---- 委托只覆盖登记的航段与有效时段 ----

    def test_delegation_scope_and_window(self):
        self.add_delegation("DELG-T1", "B单位", "X2")
        # 未登记辖段：X3 不在委托内，不能签发
        notice = self.add_notice("H30", "B单位", "X3")
        entry, msg = self.issue(notice)
        self.assertIsNone(entry, msg)
        self.assertIn("无合法签发授权", msg)
        # 超出有效时段：委托 2026-12-31 截止
        notice2 = self.add_notice("H31", "B单位", "X2")
        entry, msg = self.issue(notice2, day="2027-01-05")
        self.assertIsNone(entry, msg)
        # 有效时段内重新提交可受理
        self.notice.run_action(notice2["id"], "提交签发")
        entry, msg = self.notice.run_action(notice2["id"], "受理签发", remark=DAY1)
        self.assertIsNotNone(entry, msg)
        self.assertEqual(entry["status"], "已签发")
        creds = self.credentials("H31", "X2")
        self.assertEqual(len(creds), 1)
        self.assertIn("DELG-T1", creds[0]["签发依据"])

    # ---- H21 先合法签发：收权后仍能查到原依据，H22 不能再签发 ----

    def test_issue_first_then_revocation_keeps_credential_and_basis(self):
        delegation = self.add_delegation("DELG-T2", "B单位", "X2")
        h21 = self.add_notice("H21", "B单位", "X2")
        route = self.add_route("R-H21", "H21", "X2")
        # 签发请求与收权同时提交（均在途），签发先受理
        self.notice.run_action(h21["id"], "提交签发")
        self.delegation.run_action(delegation["id"], "提交收回")
        entry, msg = self.notice.run_action(h21["id"], "受理签发", remark=DAY1)
        self.assertIsNotNone(entry, msg)
        self.assertEqual(entry["status"], "已签发")
        # 收权随后受理
        entry, msg = self.delegation.run_action(delegation["id"], "受理收回")
        self.assertEqual(entry["status"], "已收回")
        # 收权不改写已生效历史：凭据仍当前有效，原签发依据可查
        creds = self.credentials("H21", "X2")
        self.assertEqual(len(creds), 1)
        self.assertIn("DELG-T2", creds[0]["签发依据"])
        # 签发生效结果已同步到路线待办
        route_row = store.find("route", route["id"])
        self.assertTrue(route_row["pending"])
        self.assertIn("签发生效:H21@X2", route_row["待办事项"])
        # 此后 B 再发 H22 不能真正签发
        h22 = self.add_notice("H22", "B单位", "X2")
        entry, msg = self.issue(h22, day=DAY2)
        self.assertIsNone(entry, msg)
        self.assertEqual(self.credentials("H22", "X2"), [])

    # ---- 收权先受理：签发请求被驳回 ----

    def test_revocation_first_blocks_issuance(self):
        delegation = self.add_delegation("DELG-T3", "B单位", "X2")
        h21 = self.add_notice("H21", "B单位", "X2")
        self.notice.run_action(h21["id"], "提交签发")
        self.delegation.run_action(delegation["id"], "提交收回")
        # 两边同时提交，收权先受理 → 只保留实际受理的合法结果
        self.delegation.run_action(delegation["id"], "受理收回")
        entry, msg = self.notice.run_action(h21["id"], "受理签发", remark=DAY1)
        self.assertIsNone(entry, msg)
        row = store.find("notice", h21["id"])
        self.assertEqual(row["status"], "签发驳回")
        self.assertEqual(self.credentials("H21", "X2"), [])

    # ---- 续发办理：同一编号同一航段只有一个当前有效凭据 ----

    def test_renewal_supersedes_and_requires_valid_delegation(self):
        delegation = self.add_delegation("DELG-T4", "B单位", "X2")
        h21 = self.add_notice("H21", "B单位", "X2")
        entry, msg = self.issue(h21)
        self.assertIsNotNone(entry, msg)
        first = self.credentials("H21", "X2")[0]
        # 值班人员续发办理：生成新凭据，旧凭据被取代
        entry, msg = self.notice.run_action(h21["id"], "续发办理", remark=DAY2)
        self.assertIsNotNone(entry, msg)
        current = self.credentials("H21", "X2")
        self.assertEqual(len(current), 1)
        self.assertEqual(current[0]["办理类型"], "续发")
        self.assertNotEqual(current[0]["凭据编号"], first["凭据编号"])
        old = [row for row in store.rows("credential")
               if row.get("凭据编号") == first["凭据编号"]][0]
        self.assertEqual(old["status"], "已被取代")
        # 委托收回后不能续发，但已生效凭据保持当前有效
        self.delegation.run_action(delegation["id"], "提交收回")
        self.delegation.run_action(delegation["id"], "受理收回")
        entry, msg = self.notice.run_action(h21["id"], "续发办理", remark=DAY3)
        self.assertIsNone(entry, msg)
        self.assertIn("续发办理未通过", msg)
        self.assertEqual(len(self.credentials("H21", "X2")), 1)

    # ---- X3 路线沿用自己的有效依据，不能借 H21 的 X2 委托 ----

    def test_x3_route_uses_own_basis_and_cannot_borrow_x2_delegation(self):
        x2_delegation = self.add_delegation("DELG-T5", "B单位", "X2")
        self.add_delegation("DELG-T6", "C单位", "X3")
        # X2 收权在途，不经过 X2 的 X3 路线沿用自己的有效依据继续办理
        self.delegation.run_action(x2_delegation["id"], "提交收回")
        n_x3 = self.add_notice("N-X3", "C单位", "X3")
        entry, msg = self.issue(n_x3)
        self.assertIsNotNone(entry, msg)
        route = self.add_route("R-X3", "N-X3", "X3")
        self.add_slot("SLOT-T1")
        entry, msg = self.route.run_action(route["id"], "申请复核时段", remark="SLOT-T1")
        self.assertEqual(entry["时段状态"], "获准")
        entry, msg = self.route.run_action(route["id"], "提交绕行核查")
        self.assertIsNotNone(entry, msg)
        self.assertEqual(entry["处置状态"], "已处置")
        entry, msg = self.route.run_action(route["id"], "实施通行限制")
        self.assertEqual(entry["通行限制"], "已实施")
        # B 单位不能借 X2 委托取得 X3 的签发资格
        n_bad = self.add_notice("N-X3B", "B单位", "X3")
        entry, msg = self.issue(n_bad)
        self.assertIsNone(entry, msg)
        self.assertEqual(self.credentials("N-X3B", "X3"), [])

    # ---- H21 签发与 X2 收权同时提交：H20 与 H21 争同一复核时段 ----

    def test_slot_race_between_h20_and_h21(self):
        delegation = self.add_delegation("DELG-T7", "B单位", "X2")
        h21 = self.add_notice("H21", "B单位", "X2")
        h20 = self.add_notice("H20", "A单位", "X2")
        # 同时提交，收权先受理 → H21 签发被驳回
        self.notice.run_action(h21["id"], "提交签发")
        self.delegation.run_action(delegation["id"], "提交收回")
        self.delegation.run_action(delegation["id"], "受理收回")
        entry, msg = self.notice.run_action(h21["id"], "受理签发", remark=DAY1)
        self.assertIsNone(entry, msg)
        # H20 有合法授权（上级固有发布权），签发成功
        entry, msg = self.issue(h20)
        self.assertIsNotNone(entry, msg)
        # 两位调度员分别从原路线申请同一复核时段
        r_h21 = self.add_route("R-H21", "H21", "X2")
        r_h20 = self.add_route("R-H20", "H20", "X2")
        slot1 = self.add_slot("SLOT-T1")
        entry, msg = self.route.run_action(r_h21["id"], "申请复核时段", remark="SLOT-T1")
        self.assertEqual(entry["时段状态"], "获准")
        entry, msg = self.route.run_action(r_h20["id"], "申请复核时段", remark="SLOT-T1")
        self.assertEqual(entry["时段状态"], "等位")
        # H21 班组持时段但无合法凭据，不能实际送审
        entry, msg = self.route.run_action(r_h21["id"], "提交绕行核查")
        self.assertIsNone(entry, msg)
        self.assertIn("签发生效凭据", msg)
        entry, msg = self.route.run_action(r_h21["id"], "实施通行限制")
        self.assertIsNone(entry, msg)
        # 下一时段：等位的 H20 接续获准并送审成功，计划范围只处置一次
        self.add_slot("SLOT-T2")
        entry, msg = self.route.run_action(r_h20["id"], "申请复核时段", remark="SLOT-T2")
        self.assertEqual(entry["时段状态"], "获准")
        entry, msg = self.route.run_action(r_h20["id"], "提交绕行核查")
        self.assertIsNotNone(entry, msg)
        self.assertEqual(entry["处置状态"], "已处置")
        entry, msg = self.route.run_action(r_h20["id"], "提交绕行核查")
        self.assertIsNone(entry, msg)
        # H21 路线关掉已耗时段后，等位申请可继续等下一场
        self.slot.run_action(slot1["id"], "关闭时段")
        entry, msg = self.route.run_action(r_h21["id"], "申请复核时段", remark="SLOT-T2")
        self.assertEqual(entry["时段状态"], "等位")

    # ---- H22 即使先约了时段也不能真正签发 ----

    def test_h22_cannot_issue_even_with_slot_reserved(self):
        delegation = self.add_delegation("DELG-T8", "B单位", "X2")
        self.delegation.run_action(delegation["id"], "提交收回")
        self.delegation.run_action(delegation["id"], "受理收回")
        h22 = self.add_notice("H22", "B单位", "X2")
        route = self.add_route("R-H22", "H22", "X2")
        self.add_slot("SLOT-T9")
        # 先约了时段
        entry, msg = self.route.run_action(route["id"], "申请复核时段", remark="SLOT-T9")
        self.assertEqual(entry["时段状态"], "获准")
        # 也不能真正签发
        entry, msg = self.issue(h22, day=DAY2)
        self.assertIsNone(entry, msg)
        self.assertEqual(self.credentials("H22", "X2"), [])
        # 无凭据：不能送审、不能实施通行限制
        entry, msg = self.route.run_action(route["id"], "提交绕行核查")
        self.assertIsNone(entry, msg)
        entry, msg = self.route.run_action(route["id"], "实施通行限制")
        self.assertIsNone(entry, msg)

    # ---- 通行限制与送审都必须有合法航段签发生效凭据 ----

    def test_restriction_requires_legal_credential(self):
        route = self.add_route("R-EMPTY", "", "X9")
        entry, msg = self.route.run_action(route["id"], "实施通行限制")
        self.assertIsNone(entry, msg)
        self.assertIn("未登记依据通告", msg)


if __name__ == "__main__":
    unittest.main()
