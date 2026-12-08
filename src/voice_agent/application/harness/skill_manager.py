"""Load operator-installed skills at turn time."""
from pathlib import Path


class SkillManager:
    """Lists and loads the same bounded set of skills from an operator-owned directory."""

    def __init__(self, root):
        self.root = Path(root).resolve()

    def _loaded(self):
        size = 0
        for path in sorted(self.root.glob("*/SKILL.md")):
            try:
                if not path.resolve().is_relative_to(self.root) or not path.is_file() or path.stat().st_size > 8192:
                    continue
                text = path.read_text(encoding="utf-8")[:8192]
            except (OSError, UnicodeError, RuntimeError):
                # A skill can disappear or be replaced during a reload.
                continue
            if size + len(text) > 16384:
                break
            size += len(text)
            yield path.parent.name, text

    def names(self):
        return [name for name, _ in self._loaded()]

    def instructions(self):
        return "".join(f"\nSkill {name}:\n{text}" for name, text in self._loaded())
