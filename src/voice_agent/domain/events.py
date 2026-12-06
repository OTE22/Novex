"""Translate a durable journal row to the event format used by live and replay clients."""
import json


def session_event(row):
    return {"sequence": row["seq"], "kind": row["kind"], "state": json.loads(row["state"])}
