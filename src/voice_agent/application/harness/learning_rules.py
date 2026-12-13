"""Closed catalogue of non-executable guidance. Also runs unchanged inside the test container."""
import hashlib
import json
import re


# Each rule has a task vocabulary, an instruction, a positive example and a counterexample.
RULES = {
    "verify": ("fix edit change implement patch code refactor test bug",
               "After editing, run an appropriate approved check. Report failures and say if verification was skipped.",
               "Fix a bug in the parser", "Summarize this article"),
    "accuracy": ("explain answer find check where what which describe summarize",
                 "Check factual claims against relevant evidence. Cite the source and identify uncertainty.",
                 "Explain the configuration", "Rename the module"),
    "tools": ("tool tools search browse read inspect repository repo files",
              "Check the available tool schemas and select the narrowest applicable tool before acting.",
              "Inspect this repository", "Draft a greeting"),
    "execution": ("run execute command script build deploy test install",
                  "Check prerequisites before execution. Inspect exit status and report errors before claiming success.",
                  "Run the build", "Write a welcome message"),
    "instructions": ("implement create change update follow requirements plan write",
                     "Identify the requested constraints first and check the final result against each one.",
                     "Implement the requested update", "Who owns this module?"),
    "speed": ("explore search inspect analyze review investigate read",
              "Start with a targeted search, reuse current evidence and avoid repeating unchanged reads.",
              "Investigate a slow query", "Write a poem"),
    "tokens": ("analyze explain summarize review compare read context",
               "Retrieve focused excerpts and summarize relevant findings concisely.",
               "Summarize the design", "Run the build"),
    "permissions": ("run execute edit install delete write deploy change",
                    "Explain the intended effect before any approval request. Respect refusals and existing limits.",
                    "Install a library", "Summarize these notes"),
}


def matches(reason, query):
    if reason not in RULES:
        return False
    words = set(re.findall(r"[^\W_]+", query[:4000].casefold()))
    return bool(words.intersection(RULES[reason][0].split()))


def fingerprint(reason):
    return hashlib.sha256(json.dumps(RULES[reason]).encode()).hexdigest()


def evaluate(reason, trigger):
    """Compare routing with and without this rule. No execution of feedback or model text."""
    _, advice, positive, negative = RULES[reason]
    checks = {"positive": matches(reason, positive), "negative": not matches(reason, negative),
              "unrelated": not matches(reason, "hello"), "bounded": 0 < len(advice) <= 180}
    if trigger:
        checks["observed"] = matches(reason, trigger)
    return checks
