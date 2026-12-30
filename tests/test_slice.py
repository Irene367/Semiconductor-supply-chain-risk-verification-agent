import copy
import json
from pathlib import Path
import tempfile
import unittest

from backend.app.graph import SnapshotGraph
from backend.app.retrieval import FilingIndex
from backend.app.service import DEMO_QUESTION, RiskService
from backend.app.snapshot import DEFAULT_SNAPSHOT, load_snapshot


class SliceTest(unittest.TestCase):
    def setUp(self):
        self.snapshot = load_snapshot()
        self.graph = SnapshotGraph(self.snapshot)
        self.index = FilingIndex(self.snapshot, "tfidf")
        self.service = RiskService(self.snapshot, self.graph, self.index)

    def test_three_companies_each_have_correct_report_and_citation(self):
        response = self.service.query(DEMO_QUESTION)
        self.assertEqual(response["status"], "ok")
        self.assertEqual([item["tool"] for item in response["trace"]],
                         ["get_graph_scope", "query_graph", "retrieve_filing_passages",
                          "retrieve_filing_passages", "retrieve_filing_passages", "verify_evidence"])
        self.assertEqual({row["company_id"] for row in response["rows"]}, {"amd", "nvda", "qcom"})
        for row in response["rows"]:
            self.assertEqual(row["review_status"], "follow_up")
            impact = row["impact"]
            if row["company_id"] == "amd":
                self.assertEqual(impact["status"], "disclosed")
                self.assertEqual(impact["kind"], "conditional_disclosure")
                self.assertEqual(impact["evidence_ids"], ["amd-risk-01"])
            else:
                self.assertEqual(impact["status"], "not_verified")
                self.assertTrue(impact["context_citations"])
            self.assertTrue(row["relationship_evidence_ids"])
            for citation in row["citations"]:
                self.assertEqual(citation["company_id"], row["company_id"])
                self.assertEqual(citation["fiscal_year"], 2025)
                self.assertEqual(citation["kind"], "wafer_foundry")
                self.assertIn("TSMC", citation["review_summary_en"])
                self.assertTrue(citation["citation_url"].startswith("https://www.sec.gov/Archives/edgar/"))

    def test_alias_and_explicit_company_filter(self):
        response = self.service.query("TSMC 晶圆供应受限，AMD 有代工依赖吗？")
        self.assertEqual(response["status"], "ok")
        self.assertEqual([row["company_id"] for row in response["rows"]], ["amd"])
        self.assertIn("7 纳米", response["rows"][0]["scope_text"])

    def test_outside_report_range(self):
        response = self.service.query("FY2024 台积电晶圆供应受限时有哪些公司？")
        self.assertEqual(response["status"], "out_of_scope")
        self.assertEqual(response["rows"], [])
        self.assertEqual([item["tool"] for item in response["trace"]], ["get_graph_scope"])

    def test_missing_evidence_keeps_other_verified_rows(self):
        original = self.index.retrieve_filing_passages
        self.index.retrieve_filing_passages = lambda q, report, ids: (
            [] if report == "amd-fy2025" else original(q, report, ids)
        )
        response = self.service.query(DEMO_QUESTION)
        self.assertEqual(response["status"], "partial")
        self.assertEqual({row["company_id"] for row in response["rows"]}, {"nvda", "qcom"})
        self.assertEqual(response["unresolved"][0]["company_id"], "amd")

    def test_wrong_report_cannot_support_relation(self):
        rows = copy.deepcopy(self.graph.edges["tsmc"])
        amd = next(item for item in rows if item["company_id"] == "amd")
        amd["report_id"] = "qcom-fy2025"
        amd["evidence_ids"] = ["qcom-wafer-01"]
        self.graph.edges["tsmc"] = rows
        response = self.service.query(DEMO_QUESTION)
        self.assertEqual(response["status"], "partial")
        self.assertNotIn("amd", [row["company_id"] for row in response["rows"]])

    def test_retrieval_filters_by_report_before_ranking(self):
        hits = self.index.retrieve_filing_passages("TSMC wafer products", "amd-fy2025", [])
        self.assertTrue(hits)
        self.assertIn("amd-wafer-01", {hit["id"] for hit in hits})
        self.assertEqual({hit["report_id"] for hit in hits}, {"amd-fy2025"})
        self.assertEqual(self.index.retrieve_filing_passages("TSMC wafer", "missing", []), [])

    def test_missing_named_risk_retains_the_wafer_relationship(self):
        original = self.index.retrieve_filing_passages
        self.index.retrieve_filing_passages = lambda q, report, ids: [
            hit for hit in original(q, report, ids) if hit["id"] != "amd-risk-01"
        ]
        row, = self.service.query("如果台积电供应受限，AMD 有什么披露？")["rows"]
        self.assertEqual(row["relationship_evidence_ids"], ["amd-wafer-01"])
        self.assertEqual(row["impact"]["status"], "not_verified")
        self.assertEqual(row["impact"]["evidence_ids"], [])

    def test_snapshot_rejects_memory_as_wafer_evidence(self):
        data = json.loads(DEFAULT_SNAPSHOT.read_text(encoding="utf-8"))
        claim = next(claim for claim in data["claims"] if claim["company_id"] == "nvda")
        claim["evidence_ids"] = ["nvda-memory-01"]
        with tempfile.TemporaryDirectory() as parent:
            seed = Path(parent) / "invalid.json"
            seed.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Invalid reviewed claim"):
                load_snapshot(seed)

    def test_empty_input_and_missing_foundry(self):
        with self.assertRaises(ValueError):
            self.service.query("  ")
        self.assertEqual(self.service.query("哪些公司有晶圆代工依赖？")["status"], "needs_clarification")


if __name__ == "__main__":
    unittest.main()
