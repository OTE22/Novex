"""Produce a new candidate from the bundled synthetic corpus. Never overwrite a deployed artifact."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from voice_agent.application.routing import train


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    dataset = Path(__file__).resolve().parents[1] / "evals" / "routing" / "synthetic.json"
    model = train(json.loads(dataset.read_text(encoding="utf-8")))
    encoded = (json.dumps(model, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
    with args.output.open("xb") as stream:
        stream.write(encoded)
    print(json.dumps({"artifact": str(args.output), "sha256": sha256(encoded).hexdigest(),
                      "dataset": model["dataset"], "holdout": model["holdout"]}))


if __name__ == "__main__":
    main()
