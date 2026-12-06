"""Score consented reference/hypothesis JSONL pairs by language cohort."""
import argparse
from collections import defaultdict
import json
from pathlib import Path

from voice_agent.evaluation import edit_distance


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pairs", type=Path)
    args = parser.parse_args()
    groups = defaultdict(lambda: [0, 0, 0, 0])
    for line in args.pairs.read_text(encoding="utf-8").splitlines():
        pair = json.loads(line)
        ref, hyp = pair["reference"], pair["hypothesis"]
        totals = groups[pair["cohort"]]
        totals[0] += edit_distance(ref.split(), hyp.split())
        totals[1] += len(ref.split())
        totals[2] += edit_distance(ref, hyp)
        totals[3] += len(ref)
    print(json.dumps({k: {"WER": we / nw if nw else None, "CER": ce / nc if nc else None}
                      for k, (we, nw, ce, nc) in groups.items()}, indent=2))


if __name__ == "__main__":
    main()
