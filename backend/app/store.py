"""Durable module records; a write transaction holds its snapshot through validation."""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def edit(self, module):
        with self.edit_modules(module):
            yield

    @contextmanager
    def edit_modules(self, *modules):
        """一次事务编辑多个模块：BEGIN IMMEDIATE 后读入各模块记录，
        提交时全部写回，保证跨模块调整（如补偿差额核对）原子生效。"""
        names = list(dict.fromkeys(modules))
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = {name: self.read(db, name) for name in names}
            token = self.active.set((db, records))
            try:
                yield
                for name, rows in records.items():
                    db.execute(
                        "UPDATE modules SET records=? WHERE name=?",
                        (json.dumps(rows, ensure_ascii=False), name),
                    )
            finally:
                self.active.reset(token)

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, records = active
            return records[module] if module in records else self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}

    def cross_module_query(self, chain: str) -> dict:
        """跨模块数据链路聚合查询，返回指定业务链路的关联数据。"""
        chain_definitions = {
            "immunity": {
                "name": "免疫链路",
                "desc": "养殖场登记→疫苗管理→免疫记录→抗体检测",
                "modules": ["farm_register", "vaccine_manage", "immunity_record", "antibody_test"],
            },
            "outbreak": {
                "name": "疫情链路",
                "desc": "疫情报告→疫区划定→扑杀处置→消毒灭源",
                "modules": ["outbreak_report", "epidemic_zone", "cull_disposal", "disinfect_work"],
            },
            "epidemiology": {
                "name": "流行病学链路",
                "desc": "流行病学调查→疫情报告→风险评估",
                "modules": ["monitor_survey", "outbreak_report", "risk_assessment"],
            },
            "quarantine": {
                "name": "检疫链路",
                "desc": "检疫监督→养殖场登记→疫情报告",
                "modules": ["quarantine_check", "farm_register", "outbreak_report"],
            },
            "supply": {
                "name": "物资链路",
                "desc": "应急物资→扑杀处置→消毒灭源",
                "modules": ["emergency_supply", "cull_disposal", "disinfect_work"],
            },
            "compensation": {
                "name": "补偿链路",
                "desc": "扑杀处置→扑杀补偿→信息报送",
                "modules": ["cull_disposal", "compensation_fund", "data_reporting"],
            },
            "management": {
                "name": "管理链路",
                "desc": "人员培训+实验室认证+跨境联防+年度总结",
                "modules": ["personnel_train", "lab_accredit", "cross_border", "annual_summary"],
            },
        }
        definition = chain_definitions.get(chain)
        if not definition:
            return {"error": f"未知链路: {chain}", "available": list(chain_definitions)}

        with closing(self.connect()) as db:
            modules_data = []
            total_records = 0
            total_pending = 0
            total_abnormal = 0
            for module in definition["modules"]:
                rows = self.read(db, module)
                by_status = {}
                for r in rows:
                    s = r.get("status", "未知")
                    by_status[s] = by_status.get(s, 0) + 1
                created = len(rows)
                pending = sum(bool(r.get("pending")) for r in rows)
                abnormal = sum(bool(r.get("abnormal")) for r in rows)
                total_records += created
                total_pending += pending
                total_abnormal += abnormal
                modules_data.append({
                    "module": module,
                    "created": created,
                    "pending": pending,
                    "abnormal": abnormal,
                    "by_status": by_status,
                    "items": rows,
                })
        return {
            "chain": chain,
            "name": definition["name"],
            "desc": definition["desc"],
            "modules": definition["modules"],
            "summary": {
                "total_records": total_records,
                "total_pending": total_pending,
                "total_abnormal": total_abnormal,
            },
            "modules_data": modules_data,
        }

    def cross_module_overview(self) -> dict:
        """返回所有业务链路的概览摘要（不含明细数据）。"""
        chains = [
            {"id": "immunity", "name": "免疫链路",
             "modules": ["farm_register", "vaccine_manage", "immunity_record", "antibody_test"]},
            {"id": "outbreak", "name": "疫情链路",
             "modules": ["outbreak_report", "epidemic_zone", "cull_disposal", "disinfect_work"]},
            {"id": "epidemiology", "name": "流行病学链路",
             "modules": ["monitor_survey", "outbreak_report", "risk_assessment"]},
            {"id": "quarantine", "name": "检疫链路",
             "modules": ["quarantine_check", "farm_register", "outbreak_report"]},
            {"id": "supply", "name": "物资链路",
             "modules": ["emergency_supply", "cull_disposal", "disinfect_work"]},
            {"id": "compensation", "name": "补偿链路",
             "modules": ["cull_disposal", "compensation_fund", "data_reporting"]},
            {"id": "management", "name": "管理链路",
             "modules": ["personnel_train", "lab_accredit", "cross_border", "annual_summary"]},
        ]
        with closing(self.connect()) as db:
            results = []
            for chain in chains:
                total_records = 0
                total_pending = 0
                total_abnormal = 0
                for module in chain["modules"]:
                    rows = self.read(db, module)
                    total_records += len(rows)
                    total_pending += sum(bool(r.get("pending")) for r in rows)
                    total_abnormal += sum(bool(r.get("abnormal")) for r in rows)
                results.append({
                    "id": chain["id"],
                    "name": chain["name"],
                    "modules": chain["modules"],
                    "total_records": total_records,
                    "total_pending": total_pending,
                    "total_abnormal": total_abnormal,
                })
        return {"chains": results}


store = Store()
