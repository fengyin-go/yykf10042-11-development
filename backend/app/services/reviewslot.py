"""复核时段领域服务：值班人员开设当班复核时段，供巡检路线调度员申请。

时段容量有限，先申请先获准；未获准的路线登记等位，可继续等下一场。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class ReviewslotService(BaseModuleService):
    MODULE = "reviewslot"
    ENTITY = "复核时段"
    OPERATION_TERM = "关闭时段"
    ACTION_HOLD = None
    LIST_FIELDS = ["时段编号", "当班班次", "容量", "获准路线", "等位路线", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["时段编号", "当班班次"]
    STATUS_ORDER = ["开放", "已满", "已结束"]
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []

    def _create_entry(self, values: dict[str, Any]):
        entry, missing = super()._create_entry(values)
        if entry is not None:
            entry["容量"] = str(values.get("容量") or "1")
            entry["获准路线"] = ""
            entry["等位路线"] = ""
        return entry, missing

    def _run_action(self, entry_id: int, action: str):
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action == "关闭时段":
            if entry.get("status") == "已结束":
                return None, "复核时段已结束"
            entry["status"] = "已结束"
            entry["pending"] = False
            return entry, "复核时段已结束"
        return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
