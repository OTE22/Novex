"""Run the fixed, self-contained guidance selector in the existing networkless OCI sandbox."""
import asyncio
import json
from pathlib import Path

from voice_agent.application.harness import learning_rules
from .docker_sandbox import _container
from .guest import COLLECT, RUN


def test_guidance(reason, trigger):
    """Allow only built-in examples and one known vocabulary word to cross into Docker."""
    if reason not in learning_rules.RULES or (trigger and trigger not in learning_rules.RULES[reason][0].split()):
        raise ValueError("Unknown learning fixture.")
    code = Path(learning_rules.__file__).read_text(encoding="utf8")
    code += f"\nprint(json.dumps(evaluate({reason!r}, {trigger!r})))\n"
    args = ["/bin/sh", "-c", RUN, "learning-check", code, COLLECT, "[]"]
    try:
        report = asyncio.run(_container("docker", "python:3.12-slim", args))
        if report.get("exit_code") != 0:
            raise ValueError("Lesson check failed.")
        return json.loads(report["output"])
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        raise ValueError("Could not test the lesson. Check local Docker and the python:3.12-slim image.") from exc
