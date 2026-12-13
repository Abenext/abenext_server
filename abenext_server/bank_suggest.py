# Copyright (c) 2026, Abenext. All rights reserved.
"""AI suggestions for bank lines the rules could not match.

The AI only proposes. Every proposal is checked here before it is returned:
the line and entries must exist, directions must agree, amounts must add up
exactly, dates must be within 7 days, and each entry is used once. Anything
that fails a check is dropped.
"""

from frappe.utils import flt, getdate

from abenext_server import ai_provider

MAX_LINES = 40
MAX_ENTRIES = 150
MAX_DAYS = 7
MIN_CONFIDENCE, MAX_CONFIDENCE = 50, 90

PROMPT = """You match bank statement lines to accounting entries for a business in Pakistan.

Rules:
- Match a line only when its bank description clearly refers to the entry's party. Allow abbreviations
  (for example KE means K-Electric or Karachi Electric), partial names, missing words such as Muhammad,
  Syed, Traders, Enterprises, Pvt Ltd, and spelling differences between English and Roman Urdu.
- The amounts of the chosen entries must add up exactly to the line amount. A line may match 1, 2 or 3 entries.
- The direction must be the same: "in" with "in", "out" with "out".
- Each entry's date must be within 7 days of the line date.
- Use each entry at most once across all lines.
- If you are not sure, leave the line out. Never guess.

Answer with JSON only, in this shape:
{"matches": [{"line": "<line id>", "entries": ["<entry id>"], "confidence": <50 to 90>, "reason": "<one short sentence>"}]}

Bank lines (id | date | direction | amount | description):
LINES

Entries (id | date | direction | amount | party | reference):
ENTRIES
"""


def _clean(text, limit):
	return " ".join(str(text or "").replace("|", "/").split())[:limit]


def suggest(payload):
	"""Return (result, units, usage). Units = number of lines sent to the AI."""
	lines = [l for l in (payload.get("lines") or [])[:MAX_LINES] if isinstance(l, dict)]
	entries = [e for e in (payload.get("candidates") or [])[:MAX_ENTRIES] if isinstance(e, dict)]
	if not lines or not entries:
		return {"matches": []}, 0, {}

	prompt = PROMPT.replace(
		"LINES",
		"\n".join(
			" | ".join(
				(
					_clean(l.get("id"), 40),
					_clean(l.get("date"), 10),
					_clean(l.get("direction"), 3),
					f"{flt(l.get('amount')):.2f}",
					_clean(l.get("description"), 300),
				)
			)
			for l in lines
		),
	).replace(
		"ENTRIES",
		"\n".join(
			" | ".join(
				(
					_clean(e.get("id"), 80),
					_clean(e.get("date"), 10),
					_clean(e.get("direction"), 3),
					f"{flt(e.get('amount')):.2f}",
					_clean(e.get("party"), 140),
					_clean(e.get("reference"), 140),
				)
			)
			for e in entries
		),
	)

	answer, usage = ai_provider.generate_json(prompt, max_output_tokens=4096)
	return {"matches": check(answer, lines, entries)}, len(lines), usage


def check(answer, lines, entries):
	"""Keep only proposals that pass every rule."""
	by_line = {str(l.get("id")): l for l in lines}
	by_entry = {str(e.get("id")): e for e in entries}
	used_entries, used_lines, accepted = set(), set(), []
	proposals = answer.get("matches") if isinstance(answer, dict) else None
	for proposal in (proposals or [])[: len(lines)]:
		if not isinstance(proposal, dict):
			continue
		line_id = str(proposal.get("line"))
		ids = [str(i) for i in (proposal.get("entries") or [])]
		line = by_line.get(line_id)
		if not line or line_id in used_lines or not 1 <= len(ids) <= 3 or len(set(ids)) != len(ids):
			continue
		if any(i not in by_entry or i in used_entries for i in ids):
			continue
		chosen = [by_entry[i] for i in ids]
		if any(e.get("direction") != line.get("direction") for e in chosen):
			continue
		if abs(sum(flt(e.get("amount")) for e in chosen) - flt(line.get("amount"))) > 0.01:
			continue
		try:
			if any(abs((getdate(e.get("date")) - getdate(line.get("date"))).days) > MAX_DAYS for e in chosen):
				continue
		except Exception:
			continue
		try:
			confidence = int(proposal.get("confidence") or MIN_CONFIDENCE)
		except (TypeError, ValueError):
			confidence = MIN_CONFIDENCE
		accepted.append(
			{
				"line": line_id,
				"entries": ids,
				"confidence": max(MIN_CONFIDENCE, min(MAX_CONFIDENCE, confidence)),
				"reason": _clean(proposal.get("reason"), 200),
			}
		)
		used_lines.add(line_id)
		used_entries.update(ids)
	return accepted
