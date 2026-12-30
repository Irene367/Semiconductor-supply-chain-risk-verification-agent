"""Fixed graph traversal for the foundry-exposure route."""
from __future__ import annotations

import os
from typing import Protocol

from .snapshot import Snapshot


class Graph(Protocol):
    name: str

    def query_graph(self, foundry_id: str) -> list[dict]: ...
    def close(self) -> None: ...


class SnapshotGraph:
    """Offline traversal of the same reviewed edges as the Neo4j importer."""

    name = "memory"

    def __init__(self, snapshot: Snapshot) -> None:
        self.edges: dict[str, list[dict]] = {}
        for claim in snapshot.claims.values():
            self.edges.setdefault(claim["foundry_id"], []).append(claim)

    def query_graph(self, foundry_id: str) -> list[dict]:
        return sorted(self.edges.get(foundry_id, []), key=lambda row: row["company_id"])

    def close(self) -> None:
        pass


MATCH_FOUNDRY = """
MATCH (company:Company)-[:DISCLOSED_FOUNDRY]->(claim:FoundryClaim)
      -[:NAMES]->(foundry:Foundry {uid: $foundry_uid})
MATCH (claim)-[:IN_REPORT]->(report:Report)<-[:FILED]-(company)
MATCH (claim)-[:SUPPORTED_BY]->(passage:Passage)<-[:HAS_PASSAGE]-(report)
WHERE claim.review_status = 'approved' AND claim.role = 'wafer_foundry'
RETURN company.id AS company_id, foundry.id AS foundry_id, claim.id AS id,
       report.id AS report_id, claim.scope AS scope,
       collect(DISTINCT passage.id) AS evidence_ids
ORDER BY company_id, id
"""

IMPORT_COMPANIES = """
UNWIND $rows AS item
MERGE (company:Company {uid: $prefix + item.id}) SET company += item
"""
IMPORT_FOUNDRIES = """
UNWIND $rows AS item
MERGE (foundry:Foundry {uid: $prefix + item.id}) SET foundry += item
"""
IMPORT_REPORTS = """
UNWIND $rows AS item
MATCH (company:Company {uid: $prefix + item.company_id})
MERGE (report:Report {uid: $prefix + item.id}) SET report += item
MERGE (company)-[:FILED]->(report)
"""
IMPORT_PASSAGES = """
UNWIND $rows AS item
MATCH (report:Report {uid: $prefix + item.report_id})
MERGE (passage:Passage {uid: $prefix + item.id}) SET passage += item
MERGE (report)-[:HAS_PASSAGE]->(passage)
"""
IMPORT_CLAIMS = """
UNWIND $rows AS item
MATCH (company:Company {uid: $prefix + item.company_id})
MATCH (foundry:Foundry {uid: $prefix + item.foundry_id})
MATCH (report:Report {uid: $prefix + item.report_id})<-[:FILED]-(company)
MERGE (claim:FoundryClaim {uid: $prefix + item.id}) SET claim += item
MERGE (company)-[:DISCLOSED_FOUNDRY]->(claim)
MERGE (claim)-[:NAMES]->(foundry)
MERGE (claim)-[:IN_REPORT]->(report)
WITH item, report, claim
UNWIND item.evidence_ids AS evidence_id
MATCH (report)-[:HAS_PASSAGE]->(passage:Passage {uid: $prefix + evidence_id})
MERGE (claim)-[:SUPPORTED_BY]->(passage)
"""


class Neo4jGraph:
    name = "neo4j"

    def __init__(self, snapshot: Snapshot, *, verify: bool = True) -> None:
        from neo4j import GraphDatabase

        self.snapshot = snapshot
        password = os.environ.get("NEO4J_PASSWORD")
        if not password:
            raise RuntimeError("请设置 NEO4J_PASSWORD，再运行 Neo4j 模式。")
        self.database = os.environ.get("NEO4J_DATABASE", "neo4j")
        self.driver = GraphDatabase.driver(
            os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687"),
            auth=(os.environ.get("NEO4J_USER", "neo4j"), password),
            connection_timeout=5,
            connection_acquisition_timeout=5,
            max_transaction_retry_time=5,
        )
        if verify:
            try:
                self._verify_snapshot()
            except Exception:
                self.driver.close()
                raise

    def _verify_snapshot(self) -> None:
        rows, _, _ = self.driver.execute_query(
            "MATCH (s:Snapshot {id: $id, state: 'ready'}) RETURN s.digest AS digest",
            id=self.snapshot.id, database_=self.database, routing_="r",
        )
        if not rows or rows[0]["digest"] != self.snapshot.digest:
            raise RuntimeError("Neo4j 中没有匹配的证据快照，请运行 seed。")

    def seed(self) -> None:
        from neo4j import unit_of_work

        for label in ("Company", "Foundry", "Report", "Passage", "FoundryClaim"):
            self.driver.execute_query(
                f"CREATE CONSTRAINT IF NOT EXISTS FOR (n:{label}) REQUIRE n.uid IS UNIQUE",
                database_=self.database,
            )
        self.driver.execute_query(
            "CREATE CONSTRAINT IF NOT EXISTS FOR (n:Snapshot) REQUIRE n.id IS UNIQUE",
            database_=self.database,
        )

        @unit_of_work(timeout=20)
        def write(tx) -> None:
            row = tx.run(
                "MERGE (s:Snapshot {id:$id}) ON CREATE SET s.digest=$digest "
                "RETURN s.digest AS digest",
                id=self.snapshot.id, digest=self.snapshot.digest,
            ).single(strict=True)
            if row["digest"] != self.snapshot.digest:
                raise ValueError("快照 ID 对应的数据已变化，请为新快照分配新 ID。")
            for statement, rows in (
                (IMPORT_COMPANIES, self.snapshot.companies),
                (IMPORT_FOUNDRIES, self.snapshot.foundries),
                (IMPORT_REPORTS, self.snapshot.reports),
                (IMPORT_PASSAGES, self.snapshot.passages),
                (IMPORT_CLAIMS, self.snapshot.claims),
            ):
                tx.run(statement, rows=list(rows.values()), prefix=self.snapshot.id + ":").consume()
            tx.run(
                "MATCH (s:Snapshot {id:$id}) SET s.state = 'ready'",
                id=self.snapshot.id,
            ).consume()

        with self.driver.session(database=self.database) as session:
            session.execute_write(write)
        self._verify_snapshot()

    def query_graph(self, foundry_id: str) -> list[dict]:
        from neo4j import Query

        rows, _, _ = self.driver.execute_query(
            Query(MATCH_FOUNDRY, timeout=5),
            foundry_uid=f"{self.snapshot.id}:{foundry_id}",
            database_=self.database,
            routing_="r",
        )
        return [dict(row) for row in rows]

    def close(self) -> None:
        self.driver.close()


def build_graph(snapshot: Snapshot, backend: str) -> Graph:
    if backend == "memory":
        return SnapshotGraph(snapshot)
    if backend == "neo4j":
        return Neo4jGraph(snapshot)
    raise ValueError(f"Unsupported graph backend: {backend}")
