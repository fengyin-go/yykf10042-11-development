"""临时委托领域服务：登记委托辖段与有效时段，收回走“提交 → 受理”两段式。

撤回在途表示收回请求已提交但尚未受理，此期间委托仍视为有权；
受理收回后委托才失效，且不改写已生效凭据的签发依据。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class DelegationService(BaseModuleService):
    MODULE = "delegation"
    ENTITY = "临时委托"
    OPERATION_TERM = "受理收回"
    ACTION_HOLD = None
    LIST_FIELDS = ["委托编号", "委托方", "受托单位", "委托航段", "有效起始", "有效截止", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["委托编号", "委托方", "受托单位", "委托航段", "有效起始", "有效截止"]
    STATUS_ORDER = ["有效", "撤回在途", "已收回"]
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS = ["受理收回"]

    def _create_entry(self, values: dict[str, Any]):
        entry, missing = super()._create_entry(values)
        if entry is not None:
            # 登记即生效的委托不算待办。
            entry["pending"] = False
        return entry, missing

    def _run_action(self, entry_id: int, action: str):
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action == "提交收回":
            if entry.get("status") != "有效":
                return None, f"当前状态「{entry.get('status')}」不能提交收回"
            entry["status"] = "撤回在途"
            entry["pending"] = True
            return entry, "临时委托收回已提交，等待受理"
        if action == "受理收回":
            if entry.get("status") != "撤回在途":
                return None, f"当前状态「{entry.get('status')}」不能受理收回"
            entry["status"] = "已收回"
            entry["pending"] = False
            entry["abnormal"] = True
            return entry, "临时委托已收回；已生效凭据的签发依据不受影响"
        return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
