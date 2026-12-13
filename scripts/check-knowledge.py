"""Probe a running local Novex with a disposable checkout. No model call unless --live is supplied."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

import httpx

from voice_agent.presentation.cli.local_launch import LOCAL_URL, client_settings, launch_root
from voice_agent.infrastructure.observability.opik import OpikExporter
from voice_agent.home import project_home


def probe(client, root, live):
    def post(path, **kwargs):
        response = client.post(path, json={"command_id": uuid4().hex, **kwargs})
        response.raise_for_status()
        return response.json()

    state = post("/sessions", timezone="UTC")
    path = "/sessions/" + state["id"]

    def current():
        return client.get(path).raise_for_status().json()

    def send(text, expected="done"):
        before = current()
        post(path + "/turns", text=text, revision=before["revision"])
        deadline = monotonic() + 180
        while monotonic() < deadline:
            result = current()
            if result["status"] not in {"queued", "approved", "executing"}:
                if result["status"] != expected:
                    raise RuntimeError(f"Expected {expected}, got {result['status']}")
                return result
            sleep(0.25)
        raise TimeoutError("Local Novex did not finish the probe.")

    try:
        send("/repo " + str(root))
        assert "@team/harbor.md" in json.loads(send("/wiki search harbor")["message"])["pages"]
        read = send("/wiki read harbor.md#Label")
        assert "Silver Heron" in json.loads(read["message"])["text"]
        print("Wiki search and section read passed. Trace", OpikExporter.turn_id(read), flush=True)
        assert json.loads(send('/tool skill__load {"name":"harbor","section":"Inspect"}')["message"])[
            "instructions"].endswith("Read the wiki label.")
        draft = {"page": "proposal.md", "text": "# Proposal\nA disposable test.", "sources": ["example.py"]}
        pending = send("/tool wiki__propose " + json.dumps(draft), "awaiting_approval")
        post(path + "/decisions", revision=pending["revision"], action="skip")
        assert not (root / ".novex/wiki/proposal.md").exists()
        assert not (project_home(root) / "wiki/proposal.md").exists()
        print("Skill section and declined wiki save passed.", flush=True)
        if live:
            # Plan mode forbids changing files or launching commands in the deployment probe.
            label = "Blue-" + uuid4().hex[:8]
            (root / ".novex/wiki/harbor.md").write_text("# Harbor\n## Label\n" + label + "\n")
            post(path + "/manage", revision=current()["revision"], action="mode", value="plan")
            result = send("The page has changed. Use skill__load for harbor and wiki__read for the Label section "
                          "of harbor.md again. Report the current harbor label in your answer.")
            report = result["retrieval"]
            print("Model trace", OpikExporter.turn_id(result), "tools", report["tools_sent"], "of",
                  report["tools_available"], "wiki candidates", report["wiki_candidates"], flush=True)
            assert report["selected_skills"][0] == "harbor" and report["wiki_candidates"] == 1
            assert label.casefold() in result["message"].casefold()
            print("Live model lookup passed.")
    finally:
        snapshot = current()
        if snapshot["status"] in {"awaiting_approval", "queued", "approved"}:
            post(path + "/decisions", revision=snapshot["revision"], action="cancel")
        post(path + "/manage", revision=current()["revision"], action="delete", value="")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Also call the configured model. Provider charges may apply.")
    args = parser.parse_args()
    base, token = client_settings(launch_root())
    if base != LOCAL_URL or not token:
        parser.error("Configure the loopback service and its operator token.")
    with TemporaryDirectory(prefix="novex-knowledge-") as directory:
        root = Path(directory).resolve()
        (root / "example.py").write_text("print(42)\n")
        wiki = root / ".novex/wiki"
        wiki.mkdir(parents=True)
        (wiki / "harbor.md").write_text("# Harbor\n## Label\nSilver Heron\n## Location\nEast\n")
        skill = root / ".novex/skills/harbor"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\ndescription: Find harbor labels\n---\n## Inspect\nRead the wiki label.")
        with httpx.Client(base_url=base, headers={"Authorization": "Bearer " + token}, timeout=60,
                          trust_env=False) as client:
            probe(client, root, args.live)


if __name__ == "__main__":
    main()
