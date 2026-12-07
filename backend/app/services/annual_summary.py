"""年度总结领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

差额调整：编制人在年度总结打开补偿差额核对单，提交更正或抵扣；同一笔差额
只有一张核对单能完成调整，旧年度不参与抵扣；发布过的披露记录保留此前入账
金额及原材料，更正说明、抵扣手续、重发记录一律追加，不覆盖原披露。
"""
from __future__ import annotations

import re
from typing import Any

from app.services.base import BaseModuleService
from app.services.compensation_fund import forms_summary
from app.store import store

# 提交更正/提交抵扣（含短别名）；重发报告（含别名）
ADJUST_ACTIONS = {"提交更正": "更正", "更正": "更正", "提交抵扣": "抵扣", "抵扣": "抵扣"}
REISSUE_ACTIONS = {"重发报告", "重发", "申请重发"}
DONE_STATES = ("已更正", "已抵扣")


def _append_text(old: Any, line: str) -> str:
    old = str(old or "").strip()
    return f"{old}；{line}" if old else line


def _year_of(row: dict[str, Any]) -> int | None:
    match = re.search(r"(\d{4})", str(row.get("总结年份") or ""))
    return int(match.group(1)) if match else None


class AnnualSummaryService(BaseModuleService):
    MODULE = "annual_summary"
    ENTITY = "总结报告"
    OPERATION_TERM = "开始编制"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "总结年份", "免疫密度", "疫情次数", "扑杀数量", "防控成效", "编制人", "编制日期", "备注说明",
        "年度披露凭据", "差额核对单", "更正说明", "抵扣手续", "重发记录",
    ]
    REQUIRED_FIELDS = ["总结年份", "免疫密度", "疫情次数"]
    STATUS_ORDER = ["编制中", "已编制", "已审核", "已发布", "已归档"]
    ACTION_RULES = {"开始编制": "已编制", "完成编制": "已审核", "审核发布": "已发布", "归档备案": "已归档"}
    NEGATIVE_ACTIONS = []

    def run_action(self, entry_id: int, action: str, remark: str | None = None) -> tuple[dict[str, Any] | None, str]:
        if action in ADJUST_ACTIONS:
            return self.submit_adjustment(entry_id, ADJUST_ACTIONS[action], remark)
        if action in REISSUE_ACTIONS:
            return self.reissue_report(entry_id)
        return super().run_action(entry_id, action)

    def submit_adjustment(
        self, entry_id: int, kind: str, remark: str | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        """提交更正/抵扣：核对单与原拨款在同一事务里核销，并发下也只有一张能完成。"""
        with store.edit_modules(self.MODULE, "compensation_fund"):
            summary = store.find(self.MODULE, entry_id)
            if summary is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            year = str(summary.get("总结年份") or "").strip()
            if kind == "抵扣" and self._is_old_year(summary):
                return None, (
                    f"{year}属于旧年度，旧年度不参与抵扣；"
                    "该笔差额只能在当期年度总结提交抵扣，或改用更正说明登记"
                )
            forms = summary.get("核对单列表") or []
            pending = [form for form in forms if form.get("状态") == "已领取"]
            if remark:
                key = remark.strip()
                matched = [
                    form for form in pending
                    if key in (form.get("拨款凭据"), form.get("核对单号"))
                ]
                if matched:
                    pending = matched
            if not pending:
                done = [form for form in forms if form.get("状态") in DONE_STATES]
                if done:
                    form = done[-1]
                    return None, (
                        f"该笔差额{form['差额金额']:g}元已{form['状态']}，进入{year}年度总结"
                        f"{form.get('去向', '')}（{form['核对单号']}，拨款凭据{form['拨款凭据']}），"
                        f"同一笔差额只有一张核对单能完成调整，不能重复提交；"
                        f"下一步如需变动请走补偿档案异议处理"
                    )
                return None, (
                    f"{year}年度总结没有待提交的补偿差额核对单；"
                    "下一步请先在补偿档案按年度披露凭据查询原拨款并领取核对单"
                )
            if len(pending) > 1:
                return None, "本年度有多份待提交核对单，请在备注说明中注明拨款凭据或核对单号"
            form = pending[0]
            comp = self._locate_compensation(form)
            if comp is None:
                return None, (
                    f"核对单{form['核对单号']}关联的原拨款（{form['披露年度']}，"
                    f"拨款凭据{form['拨款凭据']}）不存在，无法提交{kind}"
                )
            comp_state = comp.get("核对单状态") or "未领取"
            if comp_state in DONE_STATES:
                form["状态"] = comp_state
                form["去向"] = str(comp.get("差额去向") or "")
                summary["差额核对单"] = forms_summary(forms)
                return None, (
                    f"该笔差额{form['差额金额']:g}元已{comp_state}（去向：{comp.get('差额去向', '')}），"
                    "同一笔差额只有一张核对单能完成调整，不能重复提交"
                )
            target = "已更正" if kind == "更正" else "已抵扣"
            ledger = "更正说明" if kind == "更正" else "抵扣手续"
            where = f"{year}年度总结#{summary['id']}{ledger}"
            form["状态"] = target
            form["去向"] = where
            summary["差额核对单"] = forms_summary(forms)
            summary[ledger] = _append_text(
                summary.get(ledger),
                f"{form['核对单号']}：拨款凭据{form['拨款凭据']}差额{form['差额金额']:g}元",
            )
            comp["核对单状态"] = target
            comp["差额去向"] = where
            return summary, (
                f"补偿差额核对单{form['核对单号']}已提交{kind}，差额{form['差额金额']:g}元"
                f"进入{where}；原拨款{form['拨款凭据']}可回查，该笔差额不能再次提交"
            )

    def reissue_report(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        """重发原报告：只追加重发记录，保留此前入账金额及原材料，不覆盖原披露。"""
        with store.edit_modules(self.MODULE, "compensation_fund"):
            summary = store.find(self.MODULE, entry_id)
            if summary is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            year = str(summary.get("总结年份") or "").strip()
            vouchers = [
                str(row.get("拨款凭据") or "").strip()
                for row in store.rows("compensation_fund")
                if str(row.get("披露年度") or "").strip() == year
                and str(row.get("拨款凭据") or "").strip()
            ]
            line = f"重发{year}原报告，原拨款凭据：{'、'.join(vouchers) if vouchers else '无'}"
            summary["重发记录"] = _append_text(summary.get("重发记录"), line)
            return summary, (
                f"{year}原报告已重发，原披露入账金额及原材料保留不变；"
                f"原拨款凭据{'、'.join(vouchers) if vouchers else '无'}可回查"
            )

    def _is_old_year(self, summary: dict[str, Any]) -> bool:
        """旧年度不参与抵扣：总结年份早于当前最新披露年度即为旧年度。"""
        current = _year_of(summary)
        if current is None:
            return False
        years = [year for row in store.rows(self.MODULE) if (year := _year_of(row)) is not None]
        return bool(years) and current < max(years)

    @staticmethod
    def _locate_compensation(form: dict[str, Any]) -> dict[str, Any] | None:
        """按披露年度+拨款凭据回查原拨款，同金额、同名场户不是关联依据。"""
        matches = [
            row for row in store.rows("compensation_fund")
            if str(row.get("披露年度") or "").strip() == form.get("披露年度")
            and str(row.get("拨款凭据") or "").strip() == form.get("拨款凭据")
        ]
        return matches[0] if len(matches) == 1 else None
