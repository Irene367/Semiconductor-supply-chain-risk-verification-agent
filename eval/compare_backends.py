"""Compare the original and real Neo4j/E5 routes on the labeled pilot."""
from __future__ import annotations

import argparse
from hashlib import file_digest
import json
from pathlib import Path

from backend.app.graph import Neo4jGraph, SnapshotGraph
from backend.app.retrieval import FilingIndex
from backend.app.service import RiskService
from backend.app.snapshot import load_snapshot
from eval.run import run

HERE = Path(__file__).resolve().parent


def _conclusion(result: dict) -> dict:
    value = {key: result[key] for key in ("status", "intent", "scope", "summary", "message", "unresolved")}
    value["rows"] = [
        {
            **{key: row[key] for key in ("company_id", "foundry_id", "scope_text", "path",
                                        "relationship_status", "review_status")},
            "impact": {key: row["impact"].get(key) for key in ("status", "kind", "condition", "summary")},
        }
        for row in result["rows"]
    ]
    return value


def _citations(result: dict) -> dict:
    def fingerprint(items: list[dict]) -> list[tuple]:
        return sorted((item["id"], item["report_id"], item["citation_url"], item["excerpt"])
                      for item in items)

    return {
        (row["company_id"], row["foundry_id"]): (
            fingerprint(row["citations"]),
            fingerprint(row["impact"]["citations"]),
            fingerprint(row["impact"]["context_citations"]),
        )
        for row in result["rows"]
    }


def _rankings(result: dict) -> dict[str, list[str]]:
    return {step["report_id"]: step["evidence_ids"] for step in result["trace"]
            if step["tool"] == "retrieve_filing_passages"}


def compare(baseline: dict, integration: dict) -> list[dict]:
    if baseline["snapshot_id"] != integration["snapshot_id"]:
        raise ValueError("Cannot compare different snapshots")
    first = {entry["id"]: entry for entry in baseline["entries"]}
    second = {entry["id"]: entry for entry in integration["entries"]}
    if first.keys() != second.keys() or len(first) != len(baseline["entries"]) or len(second) != len(integration["entries"]):
        raise ValueError("Evaluation case IDs differ or are duplicated")

    checks = []
    for case_id, left_entry in first.items():
        right_entry = second[case_id]
        if left_entry["question"] != right_entry["question"]:
            raise ValueError(f"Different questions for {case_id}")
        left, right = left_entry["result"], right_entry["result"]
        left_rank, right_rank = _rankings(left), _rankings(right)
        checks.append({
            "id": case_id, "group": right_entry["group"],
            "conclusion_identical": _conclusion(left) == _conclusion(right),
            "citations_identical": _citations(left) == _citations(right),
            "has_citations": bool(_citations(left) or _citations(right)),
            "ranking_identical": left_rank == right_rank,
            "ranking_changes": {
                report: {"baseline": left_rank.get(report, []), "integration": right_rank.get(report, [])}
                for report in sorted(left_rank.keys() | right_rank.keys())
                if left_rank.get(report, []) != right_rank.get(report, [])
            },
            "baseline_passed": left_entry["passed"], "integration_passed": right_entry["passed"],
        })
    return checks


def write_report(bundle: dict, output: Path, result_path: Path) -> None:
    a, b = bundle["baseline"], bundle["integration"]
    checks = bundle["checks"]
    total = len(checks)
    conclusions = sum(x["conclusion_identical"] for x in checks)
    citation_checks = [x for x in checks if x["has_citations"]]
    citations = sum(x["citations_identical"] for x in citation_checks)
    changed = sum(not x["ranking_identical"] for x in checks)
    prior = bundle["saved_baseline_checks"]
    db_only = bundle["graph_only"]
    db_checks = bundle["graph_only_checks"]
    embedding = bundle["embedding"]
    neo4j = bundle["neo4j"]
    result_link = f"./{result_path.name}" if result_path.parent == output.parent else result_path.as_posix()
    lines = [
        "# Neo4j 与 E5 联调｜12 题复跑", "",
        f"快照 {b['snapshot_id']}，共 {b['passages']} 条证据。三组使用相同问题、审核口径和快照。",
        f"已保存的首轮结果与本次重跑基线有 {sum(x['conclusion_identical'] and x['citations_identical'] for x in prior)}/{len(prior)} 题的结论和引用一致。", "",
        "| 模式 | 评测通过 | 召回后正确排除的封测／存储片段 |",
        "| --- | --- | --- |",
        f"| 内存图谱＋BM25/TF-IDF | {a['passed']}/{a['total']} | {len(a['distinct_distractors_retrieved_and_excluded'])} 条 |",
        f"| Neo4j＋BM25/TF-IDF | {db_only['passed']}/{db_only['total']} | {len(db_only['distinct_distractors_retrieved_and_excluded'])} 条 |",
        f"| Neo4j＋BM25/E5 | {b['passed']}/{b['total']} | {len(b['distinct_distractors_retrieved_and_excluded'])} 条 |", "",
        f"**结论、范围和影响状态 {conclusions}/{total} 题一致；有引用的 {citations}/{len(citation_checks)} 题引用完全一致。** "
        f"候选段落顺序或召回集合发生变化的有 {changed}/{total} 题。", "",
        f"仅切换图谱后端时，检索候选和顺序有 {sum(x['ranking_identical'] for x in db_checks)}/{total} 题一致。", "",
        f"运行版本为 Neo4j {neo4j['version']} {neo4j['edition']}，E5 使用 {embedding['model']} 的 "
        f"{embedding.get('artifact', embedding.get('revision', '默认修订'))}，{embedding['runtime']}，{embedding['dimensions']} 维。", "",
        "| 题号 | 核查点 | 结论 | 最终引用 | 检索候选或顺序 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for case in checks:
        conclusion = "一致" if case["conclusion_identical"] else "有差异"
        citation = ("一致" if case["citations_identical"] else "有差异") if case["has_citations"] else "无引用"
        ranking = "一致" if case["ranking_identical"] else "有差异"
        lines.append(f"| {case['id']} | {case['group']} | {conclusion} | {citation} | {ranking} |")
    lines += ["", "引用比较覆盖代工关系、具名条件性风险和一般风险背景的证据编号、报告、URL 与引文。"
              "这组结果回答的是换后端后能否复现首条链路，样本范围是既有 12 题。", "",
              f"[逐题结果、候选差异及模型校验值]({result_link}) · "
              "[E5 ONNX 官方文件](https://huggingface.co/intfloat/multilingual-e5-small/tree/main/onnx)", ""]
    output.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", type=Path, default=HERE / "cases.json")
    parser.add_argument("--previous", type=Path, default=HERE / "results.json")
    parser.add_argument("--output", type=Path, default=HERE / "neo4j-e5-results.json")
    parser.add_argument("--report", type=Path, default=HERE / "neo4j-e5-report.md")
    args = parser.parse_args()
    previous = json.loads(args.previous.read_text(encoding="utf-8"))
    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    with args.cases.open("rb") as source:
        cases_digest = file_digest(source, "sha256").hexdigest()
    snapshot = load_snapshot()

    baseline = run(cases, RiskService(snapshot, SnapshotGraph(snapshot), FilingIndex(snapshot, "tfidf")))
    graph = Neo4jGraph(snapshot)
    try:
        graph_only = run(cases, RiskService(snapshot, graph, FilingIndex(snapshot, "tfidf")))
        components, _, _ = graph.driver.execute_query(
            "CALL dbms.components() YIELD versions, edition RETURN versions[0] AS version, edition",
            database_=graph.database, routing_="r",
        )
        index = FilingIndex(snapshot, "e5")
        integration = run(cases, RiskService(snapshot, graph, index))
    finally:
        graph.close()

    previous_checks = compare(previous, baseline)
    graph_only_checks = compare(baseline, graph_only)
    checks = compare(baseline, integration)
    bundle = {
        "snapshot_id": snapshot.id, "snapshot_sha256": snapshot.digest, "cases_sha256": cases_digest,
        "neo4j": dict(components[0]), "embedding": index.embedding_metadata,
        "baseline": baseline, "graph_only": graph_only, "integration": integration,
        "graph_only_checks": graph_only_checks,
        "saved_baseline_checks": previous_checks, "checks": checks,
    }
    args.output.write_text(json.dumps(bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    write_report(bundle, args.report, args.output)
    stable = sum(entry["conclusion_identical"] and entry["citations_identical"] for entry in checks)
    print(f"Neo4j/E5: {integration['passed']}/{integration['total']} passed; "
          f"conclusions and citations identical in {stable}/{len(checks)} cases")
    if integration["passed"] != integration["total"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
