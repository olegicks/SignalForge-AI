"""Print docs/evaluation-results.json as compact tables: python -m evaluation.show"""

import json
import sys
from pathlib import Path


def main(path: str = "../docs/evaluation-results.json") -> None:
    report = json.loads(Path(path).read_text())
    meta = report.get("meta", {})
    print(f"split {report['split']} | {json.dumps(meta)}")
    for horizon, block in report["horizons"].items():
        for part, data in block.items():
            print(f"\n== {horizon}-day, {part}")
            for name, m in data["strategies"].items():
                print(
                    f"  {name:18} windows={m['windows']:4} days={m['days']:3} calls={m['calls']:4} "
                    f"coverage={m['coverage']} hit={m['hit_rate']} wilson={m['wilson_ci']} "
                    f"day-boot={m['day_bootstrap_ci']} chance={m['chance']} "
                    f"edge={m['avg_excess_in_call_direction']} brier={m['brier']}"
                )
            for pair, c in data["comparisons"].items():
                verdict = "significant" if c["significant"] else "not significant"
                print(f"  {pair:32} diff={c['difference']} ci={c['ci']} ({verdict})")


if __name__ == "__main__":
    main(*sys.argv[1:])
