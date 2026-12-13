# Copyright (c) 2026, Abenext. All rights reserved.
"""The AI provider. Only this file knows which provider is used.

Key and model come from this site's config:
  bench --site <site> set-config gemini_api_key "..."
  bench --site <site> set-config gemini_model "gemini-3.5-flash-lite"   (optional)
"""

import json
import time

import frappe
import requests

DEFAULT_MODEL = "gemini-3.5-flash-lite"
URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
TIMEOUT = (15, 100)

PLAIN_ERRORS = {
	400: "The AI provider rejected the request. Check the model name in the server settings.",
	401: "The AI provider key is not valid.",
	403: "The AI provider key is not allowed to use this model or project.",
	404: "The AI model was not found. Check the model name in the server settings.",
	402: "The AI provider credit is used up. Add credit to the provider project.",
	429: "The AI provider limit is reached. Try again later or raise the provider limit.",
}


class ProviderError(Exception):
	pass


def _log(title, detail):
	frappe.log_error(title=title, message=detail[:4000])


def generate_json(prompt, max_output_tokens=2048):
	"""Ask the model for a JSON answer. Returns (parsed_json, usage_dict)."""
	key = frappe.conf.get("gemini_api_key")
	if not key:
		raise ProviderError("The AI provider key is not configured on the server.")
	model = frappe.conf.get("gemini_model") or DEFAULT_MODEL
	body = {
		"contents": [{"role": "user", "parts": [{"text": prompt}]}],
		"generationConfig": {
			"responseMimeType": "application/json",
			"temperature": 0,
			"maxOutputTokens": max_output_tokens,
		},
	}

	started = time.time()
	for attempt in (1, 2):
		try:
			response = requests.post(
				URL.format(model=model),
				json=body,
				timeout=TIMEOUT,
				headers={"x-goog-api-key": key, "Content-Type": "application/json"},
			)
		except requests.Timeout as exc:
			_log("AI provider timeout", "After %.1f s: %r" % (time.time() - started, exc))
			raise ProviderError("The AI provider took too long to answer.")
		except requests.RequestException as exc:
			_log("AI provider unreachable", "After %.1f s: %r" % (time.time() - started, exc))
			raise ProviderError(
				"The AI provider could not be reached from the server. See the server's Error Log."
			)
		# The provider is sometimes briefly overloaded; one quiet retry hides that from users.
		if response.status_code == 503 and attempt == 1:
			time.sleep(3)
			continue
		break

	if response.status_code != 200:
		_log(
			"AI provider error",
			"HTTP %s after %.1f s: %s" % (response.status_code, time.time() - started, response.text),
		)
		if response.status_code >= 500:
			raise ProviderError("The AI provider is having problems. Try again in a few minutes.")
		raise ProviderError(
			PLAIN_ERRORS.get(
				response.status_code, "The AI provider returned an error (HTTP %s)." % response.status_code
			)
		)

	data = response.json()
	usage = data.get("usageMetadata") or {}
	try:
		candidate = data["candidates"][0]
		text = "".join(part.get("text", "") for part in (candidate.get("content") or {}).get("parts", []))
		parsed = json.loads(text)
	except (KeyError, IndexError, ValueError):
		_log("AI provider unreadable answer", json.dumps(data)[:4000])
		raise ProviderError("The AI provider returned an answer that could not be read.")
	return parsed, {
		"model": model,
		"input_tokens": usage.get("promptTokenCount") or 0,
		"output_tokens": (usage.get("candidatesTokenCount") or 0) + (usage.get("thoughtsTokenCount") or 0),
	}
