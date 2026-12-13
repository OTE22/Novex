"""Measure ranking on synthetic in-memory catalogs. No disk scan or model inference is included."""
import json
from statistics import median
from time import perf_counter
from unittest.mock import patch

from voice_agent.application.harness.skill_manager import SkillManager


def benchmark(count):
    catalog = {f"workflow-{index}": {"description": f"Inspect records for component{index} configuration.",
                                   "size": 70, "project": False, "always": False} for index in range(count)}
    manager = SkillManager()
    chars, elapsed, hits = [], [], 0
    with patch.object(manager, "_skills", return_value=catalog):
        for index in (count - 1, count // 2, 0, count // 3, count // 4):
            report = {}
            started = perf_counter()
            instructions = manager.instructions(f"Explain component{index} configuration", report)
            elapsed.append((perf_counter() - started) * 1000)
            hits += report["selected_skills"][0] == f"workflow-{index}"
            chars.append(len(instructions))
    return {"skills": count, "top_1_of_5": hits, "max_prompt_characters": max(chars),
            "median_ranking_ms": round(median(elapsed), 2)}


if __name__ == "__main__":
    results = [benchmark(size) for size in (10, 100, 1000, 10000)]
    print(json.dumps(results, indent=2))
    raise SystemExit(int(any(row["top_1_of_5"] < 5 or row["max_prompt_characters"] > 1600 for row in results)))
