"""签发凭据领域服务：航段签发生效凭据的查询入口。

凭据只能由航行通告的受理签发或续发办理生成，不接受手工登记；
签发依据是生成时点的快照，事后收回委托不改写历史，
因此收权后仍可在此查到原签发依据。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService


class CredentialService(BaseModuleService):
    MODULE = "credential"
    ENTITY = "签发凭据"
    OPERATION_TERM = ""
    ACTION_HOLD = None
    LIST_FIELDS = ["凭据编号", "通告编号", "航段", "发布单位", "签发依据", "办理类型", "签发时间", "登记编号", "负责人", "附注"]
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER = ["当前有效", "已被取代"]
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []

    def _create_entry(self, values: dict[str, Any]):
        return None, ["签发凭据只能由受理签发或续发办理生成，不接受登记"]
