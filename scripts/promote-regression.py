"""Promote reviewed guidance regression candidates (from `python -m voice_agent.quality --emit DIR`) into CI."""
import argparse
from pathlib import Path

from voice_agent.quality import SUITE, promote


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidates", nargs="+", type=Path, help="Reviewed candidate files.")
    parser.add_argument("--suite", type=Path, default=SUITE)
    args = parser.parse_args()
    for path in args.candidates:
        print(("Promoted " if promote(path, args.suite) else "Already present ") + str(path))


if __name__ == "__main__":
    main()
