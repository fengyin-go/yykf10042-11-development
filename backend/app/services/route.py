"""巡检路线领域服务：在既有确认流程外，新增复核时段申请、绕行核查与通行限制。

规则要点：
- 路线按有权发布的实际范围办理：绕行核查与通行限制只认本路线
  依据通告名下的当前有效航段签发生效凭据，不能借用其他通告的委托。
- 复核时段先申请先获准，未获准的等位申请可继续等下一场。
- 获准时段的班组可从路线实际提交绕行核查，对计划范围只做一次处置。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class RouteService(BaseModuleService):
    MODULE = "route"
    ENTITY = "巡检路线"
    OPERATION_TERM = "确认路线"
    ACTION_HOLD = None
    LIST_FIELDS = ["路线名称", "包含航段", "巡检周期", "优先级", "依据通告", "复核时段",
                   "时段状态", "处置状态", "通行限制", "待办事项", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["路线名称", "包含航段", "巡检周期"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认路线": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _create_entry(self, values: dict[str, Any]):
        entry, missing = super()._create_entry(values)
        if entry is not None:
            entry["时段状态"] = "未申请"
            entry["处置状态"] = "未处置"
            entry["通行限制"] = "未实施"
            entry["待办事项"] = ""
            entry["复核时段"] = str(values.get("复核时段") or "")
            entry["依据通告"] = str(values.get("依据通告") or "")
        return entry, missing

    def run_action(self, entry_id: int, action: str, remark: str | None = None):
        if action == "申请复核时段":
            with store.edit(self.MODULE, "reviewslot"):
                return self._apply_slot(entry_id, remark)
        return super().run_action(entry_id, action, remark=remark)

    def _run_action(self, entry_id: int, action: str):
        if action == "提交绕行核查":
            return self._submit_detour(entry_id)
        if action == "实施通行限制":
            return self._implement_restriction(entry_id)
        return super()._run_action(entry_id, action)

    # ---- 复核时段 ----

    def _apply_slot(self, entry_id: int, remark: str | None):
        """调度员申请当班复核时段；remark 可指定时段编号，缺省取最早开放时段。"""
        route = store.find(self.MODULE, entry_id)
        if route is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        slots = store.rows("reviewslot")
        if route.get("时段状态") == "获准":
            current = next(
                (s for s in slots
                 if str(s.get("时段编号") or "") == str(route.get("复核时段") or "")),
                None,
            )
            # 已获准且时段未结束，不能重复申请；时段已结束可等下一场。
            if current is not None and current.get("status") != "已结束":
                return None, f"已获准复核时段{route.get('复核时段')}，不能重复申请"
        want = (remark or "").strip()
        if want:
            slot = next((s for s in slots if str(s.get("时段编号") or "") == want), None)
            if slot is None:
                return None, f"复核时段{want}不存在"
        else:
            open_slots = [s for s in slots if s.get("status") == "开放"]
            if not open_slots:
                return None, "当前没有开放的复核时段，请等下一场"
            slot = open_slots[0]
        if slot.get("status") == "已结束":
            return None, f"复核时段{slot.get('时段编号')}已结束，请等下一场"
        route_key = str(route.get("登记编号") or route.get("路线名称") or "")
        granted = self._split(slot.get("获准路线"))
        waiting = self._split(slot.get("等位路线"))
        if route_key in granted or route_key in waiting:
            return None, f"该路线已在复核时段{slot.get('时段编号')}申请过"
        route["复核时段"] = str(slot.get("时段编号") or "")
        route["pending"] = True
        capacity = int(str(slot.get("容量") or "1"))
        if slot.get("status") == "开放" and len(granted) < capacity:
            granted.append(route_key)
            slot["获准路线"] = ",".join(granted)
            if len(granted) >= capacity:
                slot["status"] = "已满"
            route["时段状态"] = "获准"
            return route, f"已获准使用复核时段{slot.get('时段编号')}，可从路线提交绕行核查"
        waiting.append(route_key)
        slot["等位路线"] = ",".join(waiting)
        route["时段状态"] = "等位"
        return route, f"复核时段{slot.get('时段编号')}已满，已登记等位，可继续等下一场"

    # ---- 绕行核查与通行限制 ----

    def _submit_detour(self, entry_id: int):
        """获准时段的班组从路线实际提交绕行核查，对计划范围做一次处置。"""
        route = store.find(self.MODULE, entry_id)
        if route is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if route.get("处置状态") == "已处置":
            return None, "计划范围已处置，不能重复送审"
        if route.get("时段状态") != "获准":
            return None, "未获准复核时段，不能从路线提交绕行核查"
        slot = next(
            (s for s in store.rows("reviewslot")
             if str(s.get("时段编号") or "") == str(route.get("复核时段") or "")),
            None,
        )
        if slot is None or slot.get("status") == "已结束":
            return None, "获准的复核时段已结束，请重新申请"
        missing = self._missing_credentials(route)
        if missing:
            return None, f"缺少合法航段签发生效凭据（{','.join(missing)}），不能实际送审"
        route["处置状态"] = "已处置"
        route["pending"] = False
        todo = str(route.get("待办事项") or "")
        route["待办事项"] = f"{todo}；绕行核查已送审" if todo else "绕行核查已送审"
        return route, "绕行核查已送审，计划范围完成一次处置"

    def _implement_restriction(self, entry_id: int):
        """实施通行限制：仍需要合法的航段签发生效凭据。"""
        route = store.find(self.MODULE, entry_id)
        if route is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        missing = self._missing_credentials(route)
        if missing:
            return None, f"缺少合法航段签发生效凭据（{','.join(missing)}），不能实施通行限制"
        route["通行限制"] = "已实施"
        return route, "通行限制已按合法航段签发生效凭据实施"

    def _missing_credentials(self, route: dict[str, Any]) -> list[str]:
        """按签发授权归属核对：只认本路线依据通告名下的当前有效凭据。"""
        notice_no = str(route.get("依据通告") or "").strip()
        planned = self._split(route.get("包含航段"))
        if not notice_no:
            return ["未登记依据通告"]
        creds = store.rows("credential")
        return [
            seg for seg in planned
            if not any(
                cred.get("通告编号") == notice_no
                and cred.get("航段") == seg
                and cred.get("status") == "当前有效"
                for cred in creds
            )
        ]

    @staticmethod
    def _split(value: Any) -> list[str]:
        return [seg.strip() for seg in str(value or "").split(",") if seg.strip()]
