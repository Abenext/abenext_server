# Copyright (c) 2026, Abenext. All rights reserved.
"""AI summary of a client's open Watchdog findings, for the morning report.

Only the findings are sent here (rule, severity, title, short details, amount),
never the client's books. The answer is plain text checked for shape and length.
"""

from frappe.utils import flt

from abenext_server import ai_provider

MAX_FINDINGS = 60

PROMPT = """You are a careful chief accountant writing a short morning note to a business owner in Pakistan.
Below are open findings from an automatic check of their ERPNext books.

Write:
- "headline": one sentence saying how many issues need attention and how serious they are.
- "summary": 2 to 4 short sentences in plain English, no jargon, explaining what matters most.
- "first_actions": up to 3 items, most important first. Each has "finding" (the exact finding number) and "action"
  (one sentence on what to check or do).

Do not invent facts beyond the findings. Do not mention AI. Answer with JSON only:
{"headline": "...", "summary": "...", "first_actions": [{"finding": 1, "action": "..."}]}

Findings (number | severity | rule | title | details | amount):
FINDINGS
"""


def _clean(text, limit):
	return " ".join(str(text or "").replace("|", "/").split())[:limit]


def summarize(payload):
	"""Return (result, units, usage). Units = number of findings summarized."""
	findings = [f for f in (payload.get("findings") or [])[:MAX_FINDINGS] if isinstance(f, dict)]
	if not findings:
		return {"headline": "", "summary": "", "first_actions": []}, 0, {}

	lines = "\n".join(
		"%d | %s | %s | %s | %s | %s"
		% (
			i,
			_clean(f.get("severity"), 10),
			_clean(f.get("rule"), 60),
			_clean(f.get("title"), 140),
			_clean(f.get("details"), 300),
			("%.2f" % flt(f.get("amount"))) if f.get("amount") else "-",
		)
		for i, f in enumerate(findings, 1)
	)
	answer, usage = ai_provider.generate_json(PROMPT.replace("FINDINGS", lines), max_output_tokens=1024)

	if not isinstance(answer, dict):
		answer = {}
	actions = []
	for item in (answer.get("first_actions") or [])[:3]:
		if not isinstance(item, dict):
			continue
		try:
			number = int(item.get("finding"))
		except (TypeError, ValueError):
			continue
		if 1 <= number <= len(findings):
			actions.append({"finding": number, "action": _clean(item.get("action"), 300)})
	return (
		{
			"headline": _clean(answer.get("headline"), 300),
			"summary": _clean(answer.get("summary"), 1200),
			"first_actions": actions,
		},
		len(findings),
		usage,
	)
