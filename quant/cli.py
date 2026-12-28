"""Local server, independent receipt verification, and reproducibility benchmark."""

import argparse
import json
import secrets
from pathlib import Path

from .market import backtest, bar_records, stress, synthetic, walk_forward
from .store import digest, verify


def main():
    parser = argparse.ArgumentParser(prog="mc1-quant")
    sub = parser.add_subparsers(dest="action", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    sub.add_parser("token")
    sub.add_parser("benchmark")
    verifier = sub.add_parser("verify")
    verifier.add_argument("file", type=Path)
    verifier.add_argument("--expected-head")
    args = parser.parse_args()
    if args.action == "serve":
        import uvicorn

        uvicorn.run("quant.api:create_app", factory=True, host=args.host, port=args.port)
    elif args.action == "token":
        print(secrets.token_urlsafe(32))
    elif args.action == "benchmark":
        bars = synthetic()["ATLAS"]
        output = {
            "mode": "synthetic",
            "data_sha256": digest(bar_records(bars)),
            "backtest": backtest(bars, "momentum"),
            "walk_forward": walk_forward(bars, "momentum", 12),
            "crash": stress(bars, "crash", 42, 1000),
        }
        output["backtest"].pop("equity")
        output["backtest"].pop("weights")
        print(json.dumps(output, indent=2))
    else:
        receipts = json.loads(args.file.read_text(encoding="utf-8"))
        valid = bool(receipts) and verify(receipts, args.expected_head)
        print("valid" if valid else "invalid")
        if not valid:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
