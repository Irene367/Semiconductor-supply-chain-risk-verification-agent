"""Load and validate the reviewed evidence snapshot."""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
from urllib.parse import quote, urlsplit

DEFAULT_SNAPSHOT = Path(__file__).resolve().parents[2] / "data" / "snapshot.json"
PASSAGE_KINDS = {
    "wafer_foundry", "foundry_risk", "assembly_test", "memory_procurement", "memory_technology"
}


@dataclass(frozen=True)
class Snapshot:
    id: str
    digest: str
    coverage_note: str
    companies: dict[str, dict]
    foundries: dict[str, dict]
    reports: dict[str, dict]
    passages: dict[str, dict]
    claims: dict[str, dict]
    risk_disclosures: dict[str, dict] = field(default_factory=dict)

    def evidence(self, passage_id: str) -> dict:
        passage = self.passages[passage_id]
        report = self.reports[passage["report_id"]]
        return {
            **passage,
            "kind": passage.get("kind", "wafer_foundry"),
            "company_id": report["company_id"],
            "fiscal_year": report["fiscal_year"],
            "period_end": report["period_end"],
            "source_url": report["url"],
            "citation_url": report["url"] + "#:~:text=" + quote(passage["text_fragment"], safe=""),
        }


def _index(records: list[dict], label: str) -> dict[str, dict]:
    result = {record["id"]: record for record in records}
    if len(result) != len(records) or not all(result):
        raise ValueError(f"Invalid or duplicate {label} IDs")
    return result


def _supports(snapshot: Snapshot, record: dict, kind: str) -> bool:
    evidence_ids = record["evidence_ids"]
    return bool(evidence_ids) and all(
        (passage := snapshot.passages.get(key)) is not None
        and passage["report_id"] == record["report_id"]
        and passage.get("kind", "wafer_foundry") == kind
        for key in evidence_ids
    )


def load_snapshot(path: Path = DEFAULT_SNAPSHOT) -> Snapshot:
    raw = path.read_bytes()
    data = json.loads(raw)
    snapshot = Snapshot(
        id=data["snapshot_id"],
        digest=hashlib.sha256(raw).hexdigest(),
        coverage_note=data["coverage_note"],
        **{key: _index(data[key], key) for key in
           ("companies", "foundries", "reports", "passages", "claims")},
        risk_disclosures=_index(data.get("risk_disclosures", []), "risk disclosures"),
    )
    for report in snapshot.reports.values():
        url = urlsplit(report["url"])
        if (url.scheme != "https" or url.hostname != "www.sec.gov"
                or not url.path.startswith("/Archives/edgar/data/")
                or report["company_id"] not in snapshot.companies
                or report["fiscal_year"] != 2025):
            raise ValueError(f"Invalid report: {report['id']}")
    for passage in snapshot.passages.values():
        if (passage["report_id"] not in snapshot.reports
                or passage.get("kind", "wafer_foundry") not in PASSAGE_KINDS
                or not passage["excerpt"].strip()
                or not passage["text_fragment"].strip()
                or passage["text_fragment"] not in passage["excerpt"]):
            raise ValueError(f"Invalid passage: {passage['id']}")
    for claim in snapshot.claims.values():
        report = snapshot.reports.get(claim["report_id"])
        if (report is None or claim["company_id"] != report["company_id"]
                or claim["foundry_id"] not in snapshot.foundries
                or claim["review_status"] != "approved"
                or claim["role"] != "wafer_foundry"
                or not _supports(snapshot, claim, "wafer_foundry")):
            raise ValueError(f"Invalid reviewed claim: {claim['id']}")
    for risk in snapshot.risk_disclosures.values():
        claim = snapshot.claims.get(risk["claim_id"])
        if (claim is None or any(risk[key] != claim[key] for key in
                                 ("company_id", "foundry_id", "report_id"))
                or risk["review_status"] != "approved"
                or risk["kind"] != "capacity_constraint"
                or not risk["condition"].strip() or not risk["impact"].strip()
                or not _supports(snapshot, risk, "foundry_risk")):
            raise ValueError(f"Invalid reviewed risk: {risk['id']}")
    return snapshot
