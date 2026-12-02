"""确认事务与证据清册的场景验收（标准库直接跑，不依赖 pytest / httpx）。

运行：PYTHONPATH=. python tests/test_confirmations.py
"""
from __future__ import annotations

import os
import tempfile

os.environ.setdefault("WORKBENCH_DB", tempfile.mktemp(suffix=".sqlite3"))

from app.services import service_for  # noqa: E402
from app.services.confirmations import confirmation_query  # noqa: E402
from app.services.evidence import EvidenceLedgerService  # noqa: E402
from app.store import store  # noqa: E402


def create(module, values):
    entry, missing = service_for(module).create_entry(values)
    assert entry is not None, missing
    return entry


def act(module, entry_id, action, **extra):
    return service_for(module).run_action(entry_id, action, extra)


def ok(module, entry_id, action, **extra):
    entry, message = act(module, entry_id, action, **extra)
    assert entry is not None, message
    return entry, message


def demo():
    material = create("material_in", {"材料名称": "钢筋", "规格型号": "HRB400", "进场数量": 10})
    ok("material_in", material["id"], "确认进场")
    rebar = create("rebar", {"验收部位": "3层梁", "规格等级": "HRB400", "绑扎间距": "200"})
    ok("rebar", rebar["id"], "确认钢筋")
    concrete = create("concrete", {"浇筑部位": "3层梁板", "浇筑方量": "30", "配合比编号": "C30"})
    ok("concrete", concrete["id"], "确认浇筑")
    report = create("test_report", {"报告编号": "R-001", "检测项目": "强度", "检测结果": "合格"})
    ok("test_report", report["id"], "提交报告")

    # 工序 I14 确认，核过 C15。
    i14 = create("inspection", {
        "工序名称": "3层梁板钢筋", "验收日期": "2026-12-01", "验收结果": "合格",
        "施工部位": "3层梁板", "浇筑记录": concrete["id"],
    })
    ok("inspection", i14["id"], "确认验收", request_id="req-i14")

    # 凭 I14 确认回执取出清册，含 I14、C15 与报告。
    service = EvidenceLedgerService()
    ledger, message = service.from_receipt(
        "inspection", i14["id"], "确认验收", "req-i14", report_id=report["id"])
    assert ledger is not None, message
    assert ledger["inspection"]["entry_id"] == i14["id"]
    assert ledger["concrete"]["entry_id"] == concrete["id"]
    assert ledger["report"]["entry_id"] == report["id"]

    # 现场签收尚未上传时撤回 C15。
    ok("concrete", concrete["id"], "撤回记录")

    # 迟到的现场清册不能替当前证据办理；真实签到写进历史核对。
    late, message = service.sign(ledger["id"], ledger["ledger_version"],
                                 {"signatures": ["张三", "李四"]})
    assert late is not None and late["status"] == "已失效", message
    assert late["history"][-1]["action"] == "历史核对"
    assert late["history"][-1]["signoff"]["signatures"] == ["张三", "李四"]

    # 旧清册不能完成线上未确认移交的新送审。
    completion = create("completion", {
        "移交项目": "3层", "移交日期": "2026-12-02", "接收单位": "业主"})
    entry, message = act("completion", completion["id"], "确认移交",
                         ledger_id=ledger["id"])
    assert entry is None, message

    # 新的工序复验接着办，旧清册永久不能再用于移交。
    ok("concrete", concrete["id"], "提交确认")
    ok("concrete", concrete["id"], "确认浇筑")
    reinspection = create("inspection", {
        "工序名称": "3层梁板复验", "验收日期": "2026-12-02", "验收结果": "合格",
        "施工部位": "3层梁板", "浇筑记录": concrete["id"],
    })
    ok("inspection", reinspection["id"], "确认验收", request_id="req-i15")
    entry, message = act("completion", completion["id"], "确认移交", ledger_id=ledger["id"])
    assert entry is None, message

    # 提交另一版有效清册并现场签收。
    fresh, message = service.from_receipt(
        "inspection", reinspection["id"], "确认验收", "req-i15", report_id=report["id"])
    assert fresh is not None, message
    signed, message = service.sign(fresh["id"], fresh["ledger_version"],
                                   {"signatures": ["王五"]})
    assert signed is not None and signed["status"] == "已签收", message

    # H6 实际办理移交，真正采用的验收与报告版本一致。
    _, message = ok("completion", completion["id"], "确认移交",
                    request_id="req-h6", ledger_id=fresh["id"])
    assert "已确认移交" in message
    adopted = [h for h in service.get_ledger(fresh["id"])["history"]
               if h["action"] == "移交采用"][-1]
    assert adopted["inspection_entry_id"] == reinspection["id"]
    assert adopted["report_entry_id"] == report["id"]
    assert service.get_ledger(fresh["id"])["adopted_by"] == completion["id"]

    # 旧签收只关联当时那本清册。
    old = service.get_ledger(ledger["id"])
    assert not old.get("adopted_by")
    assert old["inspection"]["entry_id"] == i14["id"]

    # 工序验收确认结果同步到移交证据待办。
    todos = store.rows("_evidence_todos")
    todo = next(t for t in todos if t["module"] == "inspection"
                and t["entry_id"] == reinspection["id"])
    assert todo["status"] == "有效"

    # I14 提交后丢回包：同一请求号重进原请求，只办理一次。
    replay, _ = act("inspection", i14["id"], "确认验收", request_id="req-i14")
    assert replay is not None
    receipts = confirmation_query("inspection", i14["id"], "req-i14")
    assert len(receipts) == 1

    # 请求号复用到无关联的一单：按新办理，不重放旧回执。
    other = create("inspection", {
        "工序名称": "4层梁板", "验收日期": "2026-12-02", "验收结果": "合格",
        "施工部位": "3层梁板"})
    fresh_result, _ = ok("inspection", other["id"], "确认验收", request_id="req-i14")
    assert fresh_result["status"] == "已确认"
    assert len(confirmation_query("inspection", other["id"], "req-i14")) == 1

    # 缺浇筑与非法动作的拒绝含义照旧。
    entry, message = act("completion", completion["id"], "乱来")
    assert entry is None and "不属于completion可执行范围" in message
    print("all checks passed")


if __name__ == "__main__":
    demo()
