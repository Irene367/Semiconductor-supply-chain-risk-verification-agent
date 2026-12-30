"""Orchestrate the foundry-exposure request and verify source-backed claims."""
from __future__ import annotations

import re
import unicodedata
from uuid import uuid4

from .graph import Graph
from .retrieval import FilingIndex
from .snapshot import Snapshot

DEMO_QUESTION = "如果台积电晶圆供应受限，这三家公司里哪些值得进一步核查？"
_QUERY_HINT = re.compile(r"供应|受限|中断|短缺|产能|依赖|代工|哪些|哪家|foundry|wafer|supply|depend", re.I)
_HYPOTHESIS = re.compile(r"如果|假设|受限|中断|短缺|if[ ]|disrupt|shortage", re.I)
_YEAR = re.compile(r"(?<![0-9])(?:fy\s*)?(20[0-9]{2})(?![0-9])", re.I)
_OTHER_INTENT = re.compile(r"对比|比较|共同|共用|替代|预测|股价|compare|common|forecast", re.I)


def normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def mentions(text: str, aliases: list[str]) -> bool:
    normalized = normalize(text)
    for alias in aliases:
        token = normalize(alias)
        if token.isascii():
            if re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", normalized):
                return True
        elif token in normalized:
            return True
    return False


def _retrieval_query(question: str) -> str:
    focus = ["Taiwan Semiconductor Manufacturing Company TSMC wafer foundry supply capacity"]
    if re.search(r"封测|封装|测试|组装|assembly|packag|atmp", question, re.I):
        focus.append("assembly testing packaging subcontractor ATMP")
    if re.search(r"存储|内存|LPDDR|HBM|memory", question, re.I):
        focus.append("memory procurement suppliers LPDDR eMMC UFS")
    return " ".join([question, *focus])


class RiskService:
    def __init__(self, snapshot: Snapshot, graph: Graph, filing_index: FilingIndex) -> None:
        self.snapshot = snapshot
        self.graph = graph
        self.filing_index = filing_index

    def get_graph_scope(self) -> dict:
        return {
            "snapshot_id": self.snapshot.id,
            "companies": list(self.snapshot.companies.values()),
            "foundries": list(self.snapshot.foundries.values()),
            "fiscal_year": 2025,
            "intent": "foundry_exposure",
            "evidence_coverage": self.snapshot.coverage_note,
            "sample_question": DEMO_QUESTION,
        }

    def _impact(self, candidate: dict, hits: list[dict], aliases: list[str], hypothesis: bool) -> dict:
        if not hypothesis:
            return {"status": "not_requested", "summary": None, "evidence_ids": [],
                    "citations": [], "context_citations": []}

        by_id = {hit["id"]: hit for hit in hits if hit["kind"] == "foundry_risk"
                 and hit["report_id"] == candidate["report_id"]}
        known_risk_ids = {key for risk in self.snapshot.risk_disclosures.values()
                          for key in risk["evidence_ids"]}
        context = [hit for key, hit in by_id.items() if key not in known_risk_ids]
        for risk in self.snapshot.risk_disclosures.values():
            if risk["claim_id"] != candidate["id"]:
                continue
            ids = risk["evidence_ids"]
            if all(key in by_id and mentions(
                    by_id[key]["excerpt"] + " " + by_id[key].get("review_summary_en", ""), aliases
            ) for key in ids):
                return {
                    "status": "disclosed", "kind": "conditional_disclosure",
                    "condition": risk["condition"],
                    "summary": f"若{risk['condition']}，{risk['impact']}。",
                    "evidence_ids": ids, "citations": [by_id[key] for key in ids],
                    "context_citations": context,
                }
        return {"status": "not_verified", "summary": "本次快照未核验到针对台积电的具体影响披露",
                "evidence_ids": [], "citations": [], "context_citations": context}

    def query(self, question: str) -> dict:
        question = question.strip()
        if not question or len(question) > 800:
            raise ValueError("问题长度须为 1–800 字符。")
        coverage = self.get_graph_scope()
        trace = [{"tool": "get_graph_scope", "snapshot_id": self.snapshot.id}]
        data = {
            "request_id": uuid4().hex,
            "snapshot_id": self.snapshot.id,
            "status": "needs_clarification",
            "intent": None,
            "scope": None,
            "summary": "",
            "message": None,
            "rows": [],
            "unresolved": [],
            "trace": trace,
        }
        years = {int(year) for year in _YEAR.findall(question)}
        if (years and years != {coverage["fiscal_year"]}) or _OTHER_INTENT.search(question):
            data.update(status="out_of_scope", message="首条链路覆盖三家公司 FY2025 的台积电晶圆代工依赖反查。")
            return data
        foundry = self.snapshot.foundries["tsmc"]
        aliases = [foundry["name"], *foundry["aliases"]]
        if not mentions(question, aliases) or not _QUERY_HINT.search(question):
            data["message"] = "请输入关于台积电晶圆供应或代工依赖的问题。"
            return data

        hypothesis = bool(_HYPOTHESIS.search(question))
        specified = [
            company["id"] for company in coverage["companies"]
            if mentions(question, [company["name"], *company["aliases"]])
        ]
        company_ids = specified or list(self.snapshot.companies)
        data.update(intent="foundry_exposure", scope={
            "foundry_id": foundry["id"], "fiscal_year": coverage["fiscal_year"],
            "company_ids": company_ids, "hypothesis": "capacity_constraint" if hypothesis else None,
        })
        graph_rows = [row for row in self.graph.query_graph(foundry["id"])
                      if row["company_id"] in company_ids]
        trace.append({"tool": "query_graph", "backend": self.graph.name,
                      "candidate_ids": [row["id"] for row in graph_rows]})

        for candidate in graph_rows:
            report_id = candidate["report_id"]
            hits = self.filing_index.retrieve_filing_passages(
                _retrieval_query(question),
                report_id, candidate["evidence_ids"],
            )
            trace.append({"tool": "retrieve_filing_passages", "report_id": report_id,
                          "ranking": f"bm25+{self.filing_index.embedding_backend}",
                          "evidence_ids": [hit["id"] for hit in hits],
                          "passage_kinds": {hit["id"]: hit["kind"] for hit in hits}})
            reviewed = self.snapshot.claims.get(candidate["id"])
            fields = ("company_id", "foundry_id", "report_id", "scope")
            valid_candidate = reviewed and all(candidate[key] == reviewed[key] for key in fields)
            evidence = [
                hit for hit in hits
                if valid_candidate and hit["id"] in reviewed["evidence_ids"]
                and hit["id"] in candidate["evidence_ids"]
                and hit["report_id"] == report_id
                and hit["company_id"] == candidate["company_id"]
                and hit["fiscal_year"] == coverage["fiscal_year"]
                and hit["kind"] == "wafer_foundry"
                and mentions(hit["excerpt"] + " " + hit.get("review_summary_en", ""), aliases)
            ]
            if not evidence:
                data["unresolved"].append({"company_id": candidate["company_id"],
                                           "reason": "本次快照未找到可支持该候选关系的原文"})
                continue
            company = self.snapshot.companies[candidate["company_id"]]
            data["rows"].append({
                "company_id": company["id"], "company": company["name"],
                "foundry_id": foundry["id"], "foundry": foundry["name"],
                "path": [company["name"], "披露晶圆代工", foundry["name"]],
                "scope_text": reviewed["scope"],
                "relationship_status": "disclosed",
                "review_status": "follow_up" if hypothesis else "not_requested",
                "impact": self._impact(candidate, hits, aliases, hypothesis),
                "excluded_evidence_ids": [
                    hit["id"] for hit in hits
                    if hit["kind"] in ("assembly_test", "memory_procurement", "memory_technology")
                ],
                "relationship_evidence_ids": [hit["id"] for hit in evidence],
                "citations": evidence,
            })
        candidate_companies = {row["company_id"] for row in graph_rows}
        for company_id in company_ids:
            if company_id not in candidate_companies:
                data["unresolved"].append({"company_id": company_id,
                                           "reason": "本次快照未收录该范围内的已审核代工关系"})
        trace.append({"tool": "verify_evidence", "supported_rows": len(data["rows"]),
                      "unresolved_count": len(data["unresolved"])})
        data["status"] = (
            ("partial" if data["unresolved"] else "ok") if data["rows"] else "insufficient_evidence"
        )
        if data["rows"]:
            names = "、".join(row["company"] for row in data["rows"])
            action = "；在该供应受限假设下列入进一步核查" if hypothesis else ""
            data["summary"] = f"已核验 {names} 在各自 FY2025 10-K 披露的台积电晶圆代工关系{action}。"
        else:
            data["message"] = "本次摘录快照缺少支持所问关系的证据。"
        return data
