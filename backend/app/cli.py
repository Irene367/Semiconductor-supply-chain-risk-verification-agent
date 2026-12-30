"""Run the vertical slice or create its Neo4j snapshot."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

from .graph import Neo4jGraph, build_graph
from .retrieval import FilingIndex
from .service import DEMO_QUESTION, RiskService
from .snapshot import load_snapshot


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("seed", help="Import the reviewed snapshot into Neo4j")
    demo = sub.add_parser("query", help="Run foundry exposure lookup")
    demo.add_argument("--question", default=DEMO_QUESTION)
    demo.add_argument("--graph", choices=("neo4j", "memory"), default=os.getenv("GRAPH_BACKEND", "neo4j"))
    demo.add_argument("--embedding", choices=("e5", "tfidf"), default=os.getenv("EMBEDDING_BACKEND", "e5"))
    demo.add_argument("--output", type=Path)
    args = parser.parse_args()

    snapshot = load_snapshot()
    if args.command == "seed":
        graph = Neo4jGraph(snapshot, verify=False)
        try:
            graph.seed()
        finally:
            graph.close()
        result = {"snapshot_id": snapshot.id, "claims": len(snapshot.claims), "status": "ready"}
    else:
        graph = build_graph(snapshot, args.graph)
        try:
            result = RiskService(snapshot, graph, FilingIndex(snapshot, args.embedding)).query(args.question)
        finally:
            graph.close()

    payload = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if getattr(args, "output", None):
        args.output.write_text(payload, encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(payload, end="")


if __name__ == "__main__":
    main()
