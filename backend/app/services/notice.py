"""航行通告领域服务：在既有确认流程外，新增临时委托核对、签发受理与续发办理。

规则要点：
- 委托只覆盖登记的航段与有效时段；撤回在途尚未生效，受理时仍视为有权。
- 签发与收权都是“提交 → 受理”两段式；同时提交时以实际受理顺序裁决，
  只保留实际受理的合法签发。
- 同一通告编号在同一航段只保留一个当前有效凭据，续发办理取代旧凭据。
- 已生效凭据的签发依据是快照，事后收回委托不改写历史。
- 签发生效结果同步到引用该通告的巡检路线待办。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class NoticeService(BaseModuleService):
    MODULE = "notice"
    ENTITY = "航行通告"
    OPERATION_TERM = "受理签发"
    ACTION_HOLD = None
    LIST_FIELDS = ["通告编号", "发布单位", "覆盖航段", "发布时间", "有效期限", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS = ["通告编号", "发布单位", "覆盖航段", "发布时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "签发在途", "已签发", "签发驳回", "已撤回"]
    ACTION_RULES = {"确认通告": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
    # 上级单位对全部航段有固有发布权，其余单位须凭临时委托核对辖段后签发。
    INHERENT_UNITS = ("A单位",)
    # 需要跨模块事务的动作：写通告与凭据，并同步巡检路线待办。
    ISSUE_ACTIONS = ("受理签发", "续发办理")

    def run_action(self, entry_id: int, action: str, remark: str | None = None):
        if action in self.ISSUE_ACTIONS:
            with store.edit(self.MODULE, "credential", "route"):
                return self._run_action(entry_id, action, remark=remark)
        return super().run_action(entry_id, action, remark=remark)

    def _run_action(self, entry_id: int, action: str, remark: str | None = None):
        if action == "提交签发":
            return self._submit_issuance(entry_id)
        if action == "受理签发":
            return self._accept_issuance(entry_id, self._business_date(remark))
        if action == "续发办理":
            return self._renewal(entry_id, self._business_date(remark))
        return super()._run_action(entry_id, action)

    # ---- 签发入口 ----

    def _submit_issuance(self, entry_id: int):
        """提交签发请求（在途），等待与可能在途的收权一起按受理顺序裁决。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if entry.get("status") not in ("草稿", "待确认", "已确认", "签发驳回"):
            return None, f"当前状态「{entry.get('status')}」不能提交签发"
        if not self._segments(entry):
            return None, "缺少覆盖航段，无法提交签发"
        entry["status"] = "签发在途"
        entry["pending"] = True
        entry["abnormal"] = False
        return entry, f"{self.ENTITY}签发请求已提交，等待受理"

    def _accept_issuance(self, entry_id: int, business_date: str):
        """受理签发：按受理时点的委托状态核对辖段，合法才生成航段签发生效凭据。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if entry.get("status") != "签发在途":
            return None, f"当前状态「{entry.get('status')}」不能受理签发"
        segments = self._segments(entry)
        unit = str(entry.get("发布单位") or "").strip()
        basis, error = self._resolve_basis(unit, segments, business_date)
        if error:
            entry["status"] = "签发驳回"
            entry["pending"] = True
            entry["abnormal"] = True
            return None, f"受理签发未通过：{error}"
        self._effect_credentials(entry, segments, basis, business_date, kind="签发")
        entry["status"] = "已签发"
        entry["pending"] = False
        entry["abnormal"] = False
        return entry, f"{self.ENTITY}已受理签发，航段签发生效凭据已生成"

    def _renewal(self, entry_id: int, business_date: str):
        """值班人员续发办理入口：重新核对委托辖段，生成新凭据并取代旧凭据。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if entry.get("status") != "已签发":
            return None, f"当前状态「{entry.get('status')}」不能办理续发"
        segments = self._segments(entry)
        unit = str(entry.get("发布单位") or "").strip()
        basis, error = self._resolve_basis(unit, segments, business_date)
        if error:
            return None, f"续发办理未通过：{error}"
        self._effect_credentials(entry, segments, basis, business_date, kind="续发")
        return entry, f"{self.ENTITY}续发办理完成，新航段签发生效凭据已生成"

    # ---- 委托核对 ----

    def _resolve_basis(self, unit: str, segments: list[str], on_date: str):
        """核对发布单位对覆盖航段在受理时点的签发授权，返回（签发依据, 错误）。"""
        if not unit:
            return None, "缺少发布单位，无法核对签发授权"
        if unit in self.INHERENT_UNITS:
            return f"固有发布权（{unit}）", None
        for row in store.rows("delegation"):
            if str(row.get("受托单位") or "").strip() != unit:
                continue
            # 已收回的委托不再授权；撤回在途尚未生效，受理时仍视为有权。
            if row.get("status") == "已收回":
                continue
            covered = self._split(row.get("委托航段"))
            if any(seg not in covered for seg in segments):
                continue
            if not (str(row.get("有效起始") or "") <= on_date <= str(row.get("有效截止") or "")):
                continue
            basis = (
                f"临时委托{row.get('委托编号')}"
                f"（{row.get('委托方')}→{unit}，{row.get('有效起始')}~{row.get('有效截止')}）"
            )
            return basis, None
        return None, (
            f"{unit}对航段{','.join(segments)}在{on_date}无合法签发授权"
            "（委托未登记、未覆盖辖段、超出有效时段或已收回）"
        )

    # ---- 凭据与路线同步 ----

    def _effect_credentials(self, entry: dict[str, Any], segments: list[str],
                            basis: str, on_date: str, kind: str) -> None:
        """生成航段签发生效凭据；同一编号同一航段只保留一个当前有效凭据。"""
        cred_rows = store.rows("credential")
        notice_no = str(entry.get("通告编号") or "").strip()
        unit = str(entry.get("发布单位") or "").strip()
        issued = []
        for seg in segments:
            for old in cred_rows:
                if (old.get("通告编号") == notice_no and old.get("航段") == seg
                        and old.get("status") == "当前有效"):
                    old["status"] = "已被取代"
            new_id = max((int(row.get("id", 0)) for row in cred_rows), default=0) + 1
            cred = {
                "id": new_id,
                "status": "当前有效",
                "pending": False,
                "abnormal": False,
                "凭据编号": f"CRED-{new_id:04d}",
                "通告编号": notice_no,
                "航段": seg,
                "发布单位": unit,
                "签发依据": basis,
                "办理类型": kind,
                "签发时间": on_date,
                "登记编号": f"CRED-{new_id:04d}",
                "负责人": str(entry.get("负责人") or ""),
                "附注": "",
            }
            cred_rows.append(cred)
            issued.append(cred)
        self._sync_route_todo(notice_no, issued)

    def _sync_route_todo(self, notice_no: str, issued: list[dict[str, Any]]) -> None:
        """签发生效结果同步到引用该通告的巡检路线待办，按路线实际范围核对。"""
        for route in store.rows("route"):
            if str(route.get("依据通告") or "").strip() != notice_no:
                continue
            planned = self._split(route.get("包含航段"))
            hits = [cred for cred in issued if cred["航段"] in planned]
            if not hits:
                continue
            route["pending"] = True
            note = "；".join(
                f"签发生效:{cred['通告编号']}@{cred['航段']}({cred['凭据编号']})"
                for cred in hits
            )
            todo = str(route.get("待办事项") or "")
            route["待办事项"] = f"{todo}；{note}" if todo else note

    # ---- 工具 ----

    @staticmethod
    def _segments(entry: dict[str, Any]) -> list[str]:
        return NoticeService._split(entry.get("覆盖航段"))

    @staticmethod
    def _split(value: Any) -> list[str]:
        return [seg.strip() for seg in str(value or "").split(",") if seg.strip()]

    @staticmethod
    def _business_date(remark: str | None) -> str:
        """受理日期：可用 remark 指定（便于值班核对委托有效时段），缺省当天。"""
        text = (remark or "").strip()
        return text or date.today().isoformat()
