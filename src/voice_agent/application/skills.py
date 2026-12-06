"""Load operator-installed skills at turn time."""
from pathlib import Path


class SkillManager:
    """Reads bounded SKILL.md instructions from an operator-owned directory."""

    def __init__(self, root):
        self.root = Path(root).resolve()

    def instructions(self):
        sections = []
        size = 0
        for path in sorted(self.root.glob("*/SKILL.md")):
            if not path.resolve().is_relative_to(self.root) or path.stat().st_size > 8192:
                continue
            text = path.read_text(encoding="utf-8")[:8192]
            if size + len(text) > 16384:
                break
            sections.append(f"\nSkill {path.parent.name}:\n{text}")
            size += len(text)
        return "".join(sections)
