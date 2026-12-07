"""扑杀补偿领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

补偿差额办理方式：按一次年度披露定位原拨款（披露年度+拨款凭据，同金额、
同名场户都不是关联依据），领取补偿差额核对单并送抵对应年度总结；
同一笔差额只有一张核对单，完成更正或抵扣后不能再次提交。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store

# 领取补偿差额核对单的动作名（含全称别名）
CLAIM_ACTIONS = {"领取核对单", "领取补偿差额核对单"}


def _to_amount(value: Any) -> float:
    try:
        return float(str(value).replace("元", "").strip())
    except (TypeError, ValueError):
        return 0.0


def forms_summary(forms: list[dict[str, Any]]) -> str:
    """把核对单列表压成列表页可读的摘要。"""
    return "；".join(
        f"{form['核对单号']}({form['状态']})" for form in forms
    )


class CompensationFundService(BaseModuleService):
    MODULE = "compensation_fund"
    ENTITY = "补偿档案"
    OPERATION_TERM = "损失核算"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "关联疫情", "补偿对象", "扑杀数量", "补偿标准", "补偿金额", "经办人", "登记日期", "备注说明",
        "披露年度", "拨款凭据", "年度披露凭据", "差额金额", "核对单状态", "差额去向",
    ]
    REQUIRED_FIELDS = ["关联疫情", "补偿对象", "扑杀数量"]
    STATUS_ORDER = ["待核算", "已核算", "已公示", "已发放", "有异议"]
    ACTION_RULES = {"损失核算": "已核算", "公示确认": "已公示", "发放补偿": "已发放", "处理异议": "有异议"}
    NEGATIVE_ACTIONS = []

    def run_action(self, entry_id: int, action: str, remark: str | None = None) -> tuple[dict[str, Any] | None, str]:
        if action in CLAIM_ACTIONS:
            return self.claim_reconcile_form(entry_id)
        return super().run_action(entry_id, action, remark)

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super()._create_entry(values)
        if entry is not None:
            entry.setdefault("核对单状态", "未领取")
        return entry, missing

    def claim_reconcile_form(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        """按一次年度披露定位原拨款，领取补偿差额核对单并送抵对应年度总结。

        定位只认披露年度+拨款凭据；核对单与年度总结在同一事务里落库，
        同一笔差额终身只有一张核对单。
        """
        with store.edit_modules(self.MODULE, "annual_summary"):
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            year = str(entry.get("披露年度") or "").strip()
            voucher = str(entry.get("拨款凭据") or "").strip()
            if not year or not voucher:
                return None, "缺少披露年度或拨款凭据，无法按年度披露定位原拨款"
            located = [
                row for row in store.rows(self.MODULE)
                if str(row.get("披露年度") or "").strip() == year
                and str(row.get("拨款凭据") or "").strip() == voucher
            ]
            if len(located) != 1 or located[0] is not entry:
                return None, f"披露年度{year}、拨款凭据{voucher}无法唯一定位原拨款，请核对凭据"
            diff = _to_amount(entry.get("差额金额"))
            if diff <= 0:
                return None, f"原拨款{voucher}没有获批差额，无需领取补偿差额核对单"
            state = entry.get("核对单状态") or "未领取"
            if state == "已领取":
                return None, (
                    f"补偿差额核对单{entry.get('核对单号', '')}已领取，"
                    "同一笔差额只有一张核对单，请到年度总结提交更正或抵扣"
                )
            if state in ("已更正", "已抵扣"):
                return None, (
                    f"该笔差额{diff:g}元已{state}（去向：{entry.get('差额去向', '')}），不能再次领取"
                )
            summary = self._locate_summary(year, str(entry.get("年度披露凭据") or "").strip())
            if summary is None:
                return None, f"未找到{year}的年度总结，补偿差额核对单无法送抵，请先编制该年度总结"
            form_no = f"核对单-{year}-{voucher}"
            forms = summary.setdefault("核对单列表", [])
            forms.append({
                "核对单号": form_no,
                "披露年度": year,
                "拨款凭据": voucher,
                "年度披露凭据": str(entry.get("年度披露凭据") or "").strip(),
                "补偿对象": str(entry.get("补偿对象") or ""),
                "差额金额": diff,
                "状态": "已领取",
                "去向": "",
            })
            summary["差额核对单"] = forms_summary(forms)
            entry["核对单状态"] = "已领取"
            entry["核对单号"] = form_no
            return entry, (
                f"已按{year}年度披露定位原拨款{voucher}，补偿差额核对单{form_no}"
                f"已领取并送抵年度总结#{summary['id']}，待编制人提交更正或抵扣"
            )

    @staticmethod
    def _locate_summary(year: str, credential: str) -> dict[str, Any] | None:
        """按披露年度找年度总结；年度披露凭据一致者优先，同金额同名场户不参与关联。"""
        candidates = [
            row for row in store.rows("annual_summary")
            if str(row.get("总结年份") or "").strip() == year
        ]
        if credential:
            exact = [
                row for row in candidates
                if str(row.get("年度披露凭据") or "").strip() == credential
            ]
            if exact:
                candidates = exact
        return candidates[0] if candidates else None
