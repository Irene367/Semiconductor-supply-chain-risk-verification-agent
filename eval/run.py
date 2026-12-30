"""Run the labeled pilot on the existing reverse-lookup pipeline."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from backend.app.graph import build_graph
from backend.app.retrieval import FilingIndex
from backend.app.service import RiskService
from backend.app.snapshot import load_snapshot

HERE = Path(__file__).resolve().parent


def score(expected: dict, result: dict) -> tuple[list[str], set[str]]:
    failures = []
    tested_exclusions = set()
    if result["status"] != expected["status"]:
        failures.append(f"status={result['status']}, expected {expected['status']}")

    rows = {row["company_id"]: row for row in result["rows"]}
    if set(rows) != set(expected["rows"]) or len(rows) != len(result["rows"]):
        failures.append("company set or duplicate rows")

    retrieved = {
        key for step in result["trace"] if step["tool"] == "retrieve_filing_passages"
        for key in step["evidence_ids"]
    }
    for company in rows.keys() & expected["rows"].keys():
        row, gold = rows[company], expected["rows"][company]
        impact = row["impact"]
        relation_ids = set(row["relationship_evidence_ids"])
        impact_ids = set(impact["evidence_ids"])
        if relation_ids != set(gold["relation"]):
            failures.append(f"{company}: relation evidence")
        if impact["status"] != gold["impact_status"] or impact_ids != set(gold["impact"]):
            failures.append(f"{company}: separate supplier-specific risk evidence")
        if impact["status"] == "disclosed" and (
            impact.get("kind") != "conditional_disclosure" or not impact.get("condition")
        ):
            failures.append(f"{company}: lost conditional qualification")
        if {item["id"] for item in impact["context_citations"]} != set(gold["context"]):
            failures.append(f"{company}: general risk context")
        if gold.get("scope_includes", "") not in row["scope_text"]:
            failures.append(f"{company}: scope qualification")

        citations = [(item, "wafer_foundry") for item in row["citations"]] + [
            (item, "foundry_risk") for item in impact["citations"]
        ]
        if ({item["id"] for item in row["citations"]} != relation_ids
                or {item["id"] for item in impact["citations"]} != impact_ids
                or any(item["company_id"] != company or item["fiscal_year"] != 2025
                       or item["kind"] != kind for item, kind in citations)):
            failures.append(f"{company}: source company, year, role, or citation mismatch")

        for key in gold["excluded"]:
            if key in retrieved and key in row["excluded_evidence_ids"] and key not in (relation_ids | impact_ids):
                tested_exclusions.add(key)
            else:
                failures.append(f"{company}: distractor {key} was not retrieved and excluded")
    return failures, tested_exclusions


def run(cases: list[dict], service: RiskService) -> dict:
    entries = []
    tested = set()
    for case in cases:
        result = service.query(case["question"])
        failures, tested_exclusions = score(case["expected"], result)
        tested.update(tested_exclusions)
        entries.append({
            "id": case["id"], "group": case["group"], "question": case["question"],
            "passed": not failures, "failures": failures,
            "distractors_retrieved_and_excluded": sorted(tested_exclusions), "result": result,
        })
    return {
        "snapshot_id": service.snapshot.id, "passages": len(service.snapshot.passages),
        "graph": service.graph.name, "retrieval": f"bm25+{service.filing_index.embedding_backend}",
        "total": len(entries), "passed": sum(entry["passed"] for entry in entries),
        "distinct_distractors_retrieved_and_excluded": sorted(tested), "entries": entries,
    }


def write_report(run_result: dict, path: Path) -> None:
    lines = [
        "# FY2025 证据快照扩充｜首轮回归", "",
        f"快照 {run_result['snapshot_id']}，审核证据 {run_result['passages']} 条。"
        f"运行方式为 {run_result['graph']} 图谱与 {run_result['retrieval']}。", "",
        f"**{run_result['passed']} / {run_result['total']} 题通过。** "
        f"命中后正确排除的不同封测、存储干扰片段共 "
        f"{len(run_result['distinct_distractors_retrieved_and_excluded'])} 条。", "",
        "| 题号 | 核查点 | 返回状态 | 评分 |", "| --- | --- | --- | --- |",
    ]
    for entry in run_result["entries"]:
        verdict = "通过" if entry["passed"] else "；".join(entry["failures"])
        lines.append(f"| {entry['id']} | {entry['group']} | {entry['result']['status']} | {verdict} |")
    lines += ["", "每题检查预期公司、关系引用、条件性影响、一般风险背景及指定干扰段落是否被检索后排除。"
              "这是对首条链路的小样本回归，图谱固定的证据关联也参与检索。", "",
              "[人工标注](./cases.json) · [逐题结果与检索轨迹](./results.json)", ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--graph", choices=("memory", "neo4j"), default="memory")
    parser.add_argument("--embedding", choices=("tfidf", "e5"), default="tfidf")
    parser.add_argument("--cases", type=Path, default=HERE / "cases.json")
    parser.add_argument("--output", type=Path, default=HERE / "results.json")
    parser.add_argument("--report", type=Path, default=HERE / "report.md")
    args = parser.parse_args()

    snapshot = load_snapshot()
    graph = build_graph(snapshot, args.graph)
    try:
        service = RiskService(snapshot, graph, FilingIndex(snapshot, args.embedding))
        cases = json.loads(args.cases.read_text(encoding="utf-8"))
        result = run(cases, service)
    finally:
        graph.close()
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    write_report(result, args.report)
    print(f"{result['passed']}/{result['total']} cases passed")
    if result["passed"] != result["total"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
