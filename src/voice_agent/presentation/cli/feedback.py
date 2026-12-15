"""Terminal survey and plain text review controls for the shared learning commands."""
from voice_agent.application.harness.learning import COMMANDS, RATINGS

HELP = {
    "/rate [good|fine|bad|skip] [REASON]": "Rate this session through its latest completed turn, with an optional reason.",
    "/reflect": "Summarize observed calls, errors, verification and usage.",
    "/learn [REASON]": "Draft a lesson. Test, approve or reject a reviewed ID with /learn ACTION ID.",
    "/learning": "Show scoped rating counts and recent learning history.",
    "/improvements": "Review drafts, isolated test results and active lessons.",
    "/regressions": "Find recurring issues in recent ratings and inspect their checks.",
    "/rollback ID": "Retire a reviewed active lesson without changing files.",
    "/case [save|list|remove ID]": "Save the latest request as a test case (with --contains, --uses or --avoids), "
                                   "list saved cases, or remove one. Run them with novex cases run.",
}


def is_learning(command, arg):
    return command == "/case" or (command in COMMANDS and (command != "/feedback" or not arg or arg.split()[0] in RATINGS))


def survey():
    print("\nHow was this session?    1 Bad    2 Fine    3 Good    4 Skip")
    pick = input("Rating [Enter to skip]  ").strip().casefold()
    rating = {"1": "bad", "2": "fine", "3": "good", "4": "skip", "": "skip"}.get(pick, pick)
    if rating not in RATINGS:
        raise ValueError("Choose good, fine, bad or skip.")
    if rating == "skip":
        return "/rate skip"
    print("1 Accuracy   2 Tools   3 Execution   4 Instructions   5 Speed")
    print("6 Tokens     7 Permissions     8 Verification     9 Other")
    reason = input("Optional reason or short explanation (wording discarded)  ").strip()
    choices = "accuracy tools execution instructions speed tokens permissions verify other".split()
    if reason in "123456789" and len(reason) == 1:
        reason = choices[int(reason) - 1]
    return ("/rate " + rating + " " + reason).rstrip()


def format_result(result):
    lines = [result["summary"] + "  ·  " + result["scope"]]
    for key in ("facts", "ratings", "issues"):
        if key in result:
            lines.append("  ".join(f"{k.replace('_', ' ')} {v}" for k, v in result[key].items()) or "No observations.")
    lines += result.get("lines", [])
    if result.get("recurring"):
        lines.append("Recurring · " + ", ".join(result["recurring"]))
    for row in result.get("history", []):
        lines.append(f"v{row['version']}  {row.get('rating', row['status'])} · {row['reason']}")
    for item in result["items"]:
        identity = item["id"]
        lines.append(f"{identity}  ·  {item['reason']}  ·  {item['status']}  ·  v{item['version']}")
        lines.append(item["advice"])
        if item["checks"]:
            lines.append("Checks · " + ", ".join(f"{k} {'passed' if v else 'failed'}" for k, v in item["checks"].items()))
        if item["status"] == "active":
            lines.append(f"Retire with /rollback {identity}")
        elif item["status"] in {"draft", "tested"}:
            if not item["stale"]:
                if item["status"] == "draft":
                    lines.append(f"Authorize fixed offline Docker checks (python:3.12-slim) with /learn test {identity}")
                else:
                    lines.append(f"Apply to matching future tasks with /learn approve {identity}")
            lines.append(f"Discard with /learn reject {identity}")
    return "\n".join(lines)
