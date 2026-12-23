"""Neutral offline control for the paired harness. Reads one packet, no answer key or model."""
import json
from collections import Counter
from pathlib import Path

text = Path("prompt.txt").read_text(encoding="utf-8")
case = json.loads(text.rsplit("\n", 1)[1])
snapshot = case["current"]
# Independently compare the current record multiset. Deliberately do not
# interpret the natural-language strategy. This is a wiring control only.
if snapshot.get("observed") is None:
    outcome = "unobserved"
elif Counter(snapshot["expected"]) == Counter(snapshot["observed"]):
    outcome = "ready"
else:
    outcome = "defect"
print(json.dumps(dict(outcome=outcome, evidence=snapshot["id"])))
