"""Semantic terminal colours: one palette per theme, rendered at the colour depth the terminal supports."""
import os
import sys

# Semantic tokens. Dark values are the reference palette; light values keep each hue but darken it for white
# backgrounds.
DARK = {"accent": "#38BDF8", "thinking": "#A78BFA", "muted": "#94A3B8", "tool": "#FBBF24", "success": "#34D399",
        "error": "#F87171", "chrome": "#334155", "agent": "#C084FC", "brand": "#FF9F43", "text": "#E2E8F0"}
LIGHT = {"accent": "#0369A1", "thinking": "#6D28D9", "muted": "#64748B", "tool": "#B45309", "success": "#047857",
         "error": "#B91C1C", "chrome": "#94A3B8", "agent": "#9333EA", "brand": "#C2410C", "text": "#0F172A"}
# Older style names used across the renderer map onto tokens, so every call site follows the theme.
ALIASES = {"cyan": "accent", "blue": "accent", "gray": "muted", "yellow": "tool", "green": "success",
           "red": "error", "magenta": "agent", "orange": "brand"}
ATTRIBUTES = {"bold": "1", "dim": "2", "italic": "3", "underline": "4", "inverse": "7"}
# The 16 standard ANSI colours as commonly rendered, with their foreground codes.
BASIC = ((30, (0, 0, 0)), (31, (205, 49, 49)), (32, (13, 188, 121)), (33, (229, 229, 16)), (34, (36, 114, 200)),
         (35, (188, 63, 188)), (36, (17, 168, 205)), (37, (229, 229, 229)), (90, (102, 102, 102)),
         (91, (241, 76, 76)), (92, (35, 209, 139)), (93, (245, 245, 67)), (94, (59, 142, 234)),
         (95, (214, 112, 214)), (96, (41, 184, 219)), (97, (255, 255, 255)))
DEPTHS = ("none", "16", "256", "truecolor")


def hex_rgb(value):
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


def cube_index(rgb):
    """Nearest entry of the xterm 256-colour palette: the 6x6x6 cube or the 24-step grey ramp."""
    levels = (0, 95, 135, 175, 215, 255)
    nearest = [min(range(6), key=lambda i: abs(levels[i] - c)) for c in rgb]
    cube = 16 + 36 * nearest[0] + 6 * nearest[1] + nearest[2]
    cube_rgb = tuple(levels[i] for i in nearest)
    grey = max(0, min(23, round((sum(rgb) / 3 - 8) / 10)))
    grey_rgb = (8 + 10 * grey,) * 3
    distance = lambda a: sum((x - y) ** 2 for x, y in zip(a, rgb))
    return cube if distance(cube_rgb) <= distance(grey_rgb) else 232 + grey


def basic_code(rgb):
    return min(BASIC, key=lambda entry: sum((x - y) ** 2 for x, y in zip(entry[1], rgb)))[0]


def detect_depth(stream=None, theme=None, environ=None):
    """Colour depth for a stream: none when disabled or not a terminal, else the best the emulator reports."""
    env = os.environ if environ is None else environ
    stream = stream or sys.stdout
    if theme == "plain" or env.get("NO_COLOR") or not getattr(stream, "isatty", lambda: False)():
        return "none"
    if env.get("COLORTERM", "").lower() in {"truecolor", "24bit"} or "WT_SESSION" in env or \
            env.get("TERM_PROGRAM") in {"iTerm.app", "vscode", "WezTerm", "ghostty"}:
        return "truecolor"
    term = env.get("TERM", "")
    if "256" in term or sys.platform == "win32":
        return "256"
    return "16" if term and term != "dumb" else "none"


class Palette:
    """Turn semantic token and attribute names into SGR escape sequences for one theme and colour depth."""

    def __init__(self, theme="dark", depth="truecolor"):
        if depth not in DEPTHS:
            raise ValueError("Unknown colour depth.")
        self.name = "light" if theme == "light" else "dark"
        self.colors = LIGHT if self.name == "light" else DARK
        self.depth = depth

    def rgb(self, token):
        return hex_rgb(self.colors[ALIASES.get(token, token)])

    def foreground(self, rgb, depth=None):
        depth = depth or self.depth
        if depth == "truecolor":
            return "38;2;%d;%d;%d" % rgb
        if depth == "256":
            return "38;5;%d" % cube_index(rgb)
        if depth == "16":
            return str(basic_code(rgb))
        return ""

    def codes(self, styles, depth=None):
        """SGR parameters for attribute names and colour tokens, in order. Unknown names are ignored."""
        out = []
        for style in styles:
            if style in ATTRIBUTES:
                out.append(ATTRIBUTES[style])
            elif ALIASES.get(style, style) in self.colors:
                code = self.foreground(self.rgb(style), depth)
                if code:
                    out.append(code)
        return out

    def paint(self, text, styles, depth=None):
        if (depth or self.depth) == "none" or not styles:
            return text
        codes = self.codes(styles, depth)
        return "\033[" + ";".join(codes) + "m" + text + "\033[0m" if codes else text
