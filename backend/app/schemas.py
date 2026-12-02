"""统一接口契约；模块字段由领域服务持有，不再为每个模块复制一份模型类。"""
from __future__ import annotations

from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


class PageResult(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int = 1
    size: int = 20


class ActionResult(BaseModel):
    ok: bool
    message: str
    entry: dict[str, Any] | None = None


class EntryPayload(BaseModel):
    values: dict[str, Any] = Field(default_factory=dict)
    remark: str | None = None


class ActionPayload(BaseModel):
    action: str
    remark: str | None = None
    # 幂等键：同一对象、同一动作、同一请求号只办理一次。前端重试/丢回包后
    # 重进原请求都带同一个 request_id，服务端据此重放原回执。
    request_id: str | None = None
    # 确认时采用的证据清册与附加信息。
    ledger_id: int | None = None
    ledger_version: int | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)

    def action_values(self) -> dict[str, Any]:
        payload = dict(self.evidence or {})
        if self.ledger_id is not None:
            payload.setdefault("ledger_id", self.ledger_id)
        if self.ledger_version is not None:
            payload.setdefault("ledger_version", self.ledger_version)
        if self.request_id:
            payload["request_id"] = self.request_id
        if self.remark:
            payload.setdefault("remark", self.remark)
        return payload


class LedgerOpenPayload(BaseModel):
    """凭确认回执取出证据清册。"""

    module: str
    entry_id: int
    action: str = "确认验收"
    request_id: str | None = None
    report_id: int | None = None
    inspection_id: int | None = None
    concrete_id: int | None = None


class LedgerSignPayload(BaseModel):
    """现场签收回传：必须带上带回来的清册版本与实际签到内容。"""

    ledger_version: int
    signoff: dict[str, Any] = Field(default_factory=dict)
