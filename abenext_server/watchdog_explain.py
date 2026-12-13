# Copyright (c) 2026, Abenext. All rights reserved.
"""AI analysis of one Watchdog finding for the dashboard's assistant panel.

Only the finding is sent. Numbers in the answer must come from the finding, so the AI cannot
invent amounts or dates.
"""

import re

from frappe.utils import flt

from abenext_server import ai_provider

PROMPT = """You are an experienced auditor explaining one finding from an automatic check of a company's ERPNext books
to a busy business owner in Pakistan.

Finding:
- Check: RULE
- Severity: SEVERITY
- Title: TITLE
- Details: DETAILS
- Amount involved: AMOUNT
- Document: REFERENCE

Write:
- "summary": 2 or 3 plain sentences: what this most likely is, and how serious it is.
- "why": up to 3 short bullet points on the business risk.
- "actions": up to 4 short, concrete next steps, most important first.

Only use numbers that appear in the finding above. Do not invent facts, names or amounts. Do not mention AI.
Answer with JSON only: {"summary": "...", "why": ["..."], "actions": ["..."]}
"""


def _clean(text, limit):
	return " ".join(str(text or "").split())[:limit]


def explain(payload):
	"""Return (result, units, usage). One unit per explanation."""
	amount = flt(payload.get("amount"))
	facts = {
		"RULE": _clean(payload.get("rule"), 60),
		"SEVERITY": _clean(payload.get("severity"), 10),
		"TITLE": _clean(payload.get("title"), 200),
		"DETAILS": _clean(payload.get("details"), 600),
		"AMOUNT": ("%.2f" % amount) if amount else "not given",
		"REFERENCE": _clean(payload.get("reference"), 120),
	}
	prompt = PROMPT
	for key, value in facts.items():
		prompt = prompt.replace(key, value)
	answer, usage = ai_provider.generate_json(prompt, max_output_tokens=900)
	if not isinstance(answer, dict):
		return {}, 1, usage

	source = " ".join(facts.values())
	allowed = set(re.findall(r"\d+", source.replace(",", "")))

	def ok(text):
		return set(re.findall(r"\d+", text.replace(",", ""))) <= allowed

	summary = _clean(answer.get("summary"), 700)
	why = [_clean(x, 200) for x in (answer.get("why") or [])[:3] if isinstance(x, str)]
	actions = [_clean(x, 200) for x in (answer.get("actions") or [])[:4] if isinstance(x, str)]
	if not summary or not ok(summary):
		return {"summary": "", "why": [], "actions": []}, 1, usage
	return (
		{"summary": summary, "why": [w for w in why if ok(w)], "actions": [a for a in actions if ok(a)]},
		1,
		usage,
	)
