"""`novex mcp`: connect remote MCP servers through the running service, the same way for every installation."""
from getpass import getpass
import sys
from urllib.parse import quote

ACTIONS = ("list", "tools", "add", "allow", "test", "remove")


def names(value):
    return [item.strip() for item in (value or "").split(",") if item.strip()]


def ask(question):
    try:
        return input(question).strip()
    except EOFError:
        return ""


def choose(offered, args, current=None):
    """Pick the tools to allow and their policies, from flags or by asking. Returns name -> read|confirm."""
    if not offered:
        raise ValueError("The server offers no tools.")
    by_name = {row["name"]: row for row in offered}
    print(f"The server offers {len(offered)} tools:")
    for number, row in enumerate(offered, 1):
        mark = "*" if current and row["name"] in current else " "
        print(f" {mark}{number:>3}. {row['name']:<32} {row['suggested']:<7} {row['description'][:70]}")
    picked = names(args.allow)
    if not picked:
        default = sorted(current) if current else [row["name"] for row in offered if row["suggested"] == "read"]
        if sys.stdin.isatty():
            hint = "Enter keeps the marked tools" if current else "Enter allows the read-only tools"
            answer = ask(f"Allow which tools? Numbers or names separated by commas, 'all', or 'none'. {hint}: ")
        else:
            answer = ""
        if answer.lower() == "all":
            picked = list(by_name)
        elif answer.lower() == "none":
            picked = []
        elif answer:
            picked = [offered[int(item) - 1]["name"] if item.isdigit() and 0 < int(item) <= len(offered) else item
                      for item in names(answer)]
        else:
            picked = default
    elif picked == ["all"]:
        picked = list(by_name)
    unknown = [name for name in picked if name not in by_name]
    if unknown:
        raise ValueError("The server does not offer: " + ", ".join(unknown))
    if not picked:
        raise ValueError("Allow at least one tool, or remove the server with novex mcp remove.")
    tools = {name: (current or {}).get(name, by_name[name]["suggested"]) for name in picked}
    for name in names(args.read):
        tools[name] = "read"
    for name in names(args.confirm):
        tools[name] = "confirm"
    stray = [name for name in names(args.read) + names(args.confirm) if name not in picked]
    if stray:
        raise ValueError("Allow a tool before setting its policy: " + ", ".join(stray))
    return tools


def token_for(args):
    """A token from stdin (--token-stdin), a hidden prompt, or none."""
    if args.token_stdin:
        return sys.stdin.readline().strip() or None
    if args.token_env or args.no_token or not sys.stdin.isatty():
        return None
    return getpass("Token for this server (input hidden; press Enter if it needs none): ").strip() or None


def describe(row):
    token = f" · token {row['token']} ({row['token_env']})" if row.get("token_env") else ""
    where = "local command" if row["local"] else row["url"]
    reads = sum(policy == "read" for policy in row["tools"].values())
    return (f"{row['name']}: {where}{token}\n  {len(row['tools'])} tools allowed "
            f"({reads} read, {len(row['tools']) - reads} ask first): " + ", ".join(sorted(row["tools"])))


def run_mcp(request, args):
    action = args.operation or "list"
    path = "/configuration/mcp"
    if action == "list":
        rows = request(path)
        print("\n".join(describe(row) for row in rows) if rows else
              "No MCP servers yet. Add one with: novex mcp add NAME URL")
        return
    if not args.server:
        raise ValueError(f"Name the server: novex mcp {action} NAME")
    target = path + "/" + quote(args.server, safe="")
    servers = {row["name"]: row for row in request(path)}
    if action == "tools":
        if args.server not in servers:
            raise ValueError("No server by that name. See novex mcp list.")
        for tool in request("/tools"):
            if tool["name"].startswith(args.server + "__"):
                print(f"{tool['name']:<40} {tool.get('policy', ''):<8} {(tool.get('description') or '')[:70]}")
        return
    if action == "remove":
        request(target, method="DELETE")
        print(f"Removed {args.server}. Its tools are no longer offered.")
        return
    if action == "test":
        report = request(target + "/test", {})
        print(f"{args.server}: {len(report['available'])} of {len(report['available']) + len(report['missing'])} "
              "allowed tools available.")
        if report["missing"]:
            print("No longer offered by the server: " + ", ".join(report["missing"]))
        return
    if action == "allow":
        current = servers.get(args.server)
        if current is None or current["local"]:
            raise ValueError("Choose a remote server from novex mcp list.")
        offered = request(path + "/probe", {"name": args.server})
        tools = choose(offered, args, current["tools"])
        row = request(target, {"url": current["url"], "tools": tools,
                               **({"token_env": current["token_env"]} if current["token_env"] else {})}, method="PUT")
        print(describe(row))
        return
    # add
    if not args.url:
        raise ValueError("Give the server URL: novex mcp add NAME URL")
    if args.server in servers:
        raise ValueError(f"{args.server} already exists. Use novex mcp allow {args.server}, or remove it first.")
    token = token_for(args)
    probe = {"url": args.url, "name": args.server}
    if token:
        probe["token"] = token
    if args.token_env:
        probe["token_env"] = args.token_env
    print("Connecting…")
    offered = request(path + "/probe", probe)
    tools = choose(offered, args)
    body = {"url": args.url, "tools": tools}
    if token:
        body["token"] = token
    if args.token_env:
        body["token_env"] = args.token_env
    row = request(target, body, method="PUT")
    print("Added. " + describe(row))
    print(f"Available now, no restart needed. Check it any time with: novex mcp test {args.server}")
