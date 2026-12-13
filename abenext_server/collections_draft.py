# Copyright (c) 2026, Abenext. All rights reserved.
"""AI wording for a payment reminder.

The AI writes only the words around the invoice table; the client adds the table and the
total from ERPNext. Any answer containing numbers we did not supply is rejected, so the AI
can never state a wrong amount, date or invoice number.
"""

import re

from abenext_server import ai_provider

TONES = {
	"Friendly": "warm and polite; assume the customer simply forgot",
	"Firm": "polite but firm; ask for payment within 7 days or an explanation",
	"Final notice": "serious and direct but respectful; ask for payment within 3 days or a call today",
}
LANGUAGES = {
	"English": "plain business English",
	"Roman Urdu": "Roman Urdu (Urdu written in English letters), polite business tone",
}

PROMPT = """Write a short payment reminder email for a business in Pakistan.

Customer: CUSTOMER
From company: COMPANY
Number of overdue invoices: COUNT
Oldest invoice is DAYS days overdue.
Tone: TONE
Language: LANGUAGE

Rules:
- The invoice table and the total are added below your text automatically. Do NOT write any amounts, invoice numbers,
  dates or other numbers, except the number of days overdue (DAYS) or the number of invoices (COUNT) if useful.
- "body": 1 to 3 short paragraphs before the table, starting with a greeting to the customer.
- "closing": 1 short paragraph after the table, ending with the company name as the sender.
- "subject": a short subject line without numbers.
- Never threaten legal action. Never mention AI.

Answer with JSON only: {"subject": "...", "body": "...", "closing": "..."}
Separate paragraphs with a blank line.
"""


def _clean(text, limit):
	return " ".join(str(text or "").split())[:limit]


def draft(payload):
	"""Return (result, units, usage). One unit per reminder."""
	tone = payload.get("tone") if payload.get("tone") in TONES else "Friendly"
	language = payload.get("language") if payload.get("language") in LANGUAGES else "English"
	days = int(payload.get("oldest_days") or 0)
	count = int(payload.get("invoice_count") or 0)
	prompt = (
		PROMPT.replace("CUSTOMER", _clean(payload.get("customer_name"), 140))
		.replace("COMPANY", _clean(payload.get("company"), 140))
		.replace("COUNT", str(count))
		.replace("DAYS", str(days))
		.replace("TONE", TONES[tone])
		.replace("LANGUAGE", LANGUAGES[language])
	)
	answer, usage = ai_provider.generate_json(prompt, max_output_tokens=800)
	if not isinstance(answer, dict):
		return {}, 1, usage

	# Numbers the AI may use: the days overdue, the invoice count, the deadlines named in the tone
	# (for example "within 3 days"), and digits that are part of the customer or company name.
	allowed = {str(days), str(count)} | set(re.findall(r"\d+", TONES[tone]))
	allowed |= set(
		re.findall(r"\d+", "%s %s" % (payload.get("customer_name") or "", payload.get("company") or ""))
	)
	result = {}
	for field, limit in (("subject", 150), ("body", 1500), ("closing", 600)):
		text = str(answer.get(field) or "").strip()[:limit]
		numbers = set(re.findall(r"\d+", text))
		if numbers - allowed:
			return {}, 1, usage  # the client falls back to its template
		result[field] = text
	if not result.get("body"):
		return {}, 1, usage
	return result, 1, usage
