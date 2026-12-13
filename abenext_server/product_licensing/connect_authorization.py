"""Connect v2 authorization policy; centrally configured, never caller-enrolled.

The scope list contains hashes only. A missing or malformed configuration
denies access. Other products retain their existing policy pending their own
review. This module has no Frappe or transport dependency.
"""

import re

DIGEST = re.compile(r"[0-9a-f]{64}")
FEATURE = re.compile(r"connect\.[a-z][a-z0-9_.]*")


def lines(value, pattern):
	if not isinstance(value, str):
		return set()
	rows = [row.strip() for row in value.splitlines() if row.strip()]
	if any(not pattern.fullmatch(row) for row in rows) or len(rows) != len(set(rows)):
		return set()
	return set(rows)


def scope_allowed(value, digest):
	return digest in lines(value, DIGEST)


def features(plan, product):
	if not plan.enabled or plan.product != "abenext_connect" or not product.enabled:
		return set()
	approved = lines(plan.get("connect_feature_ids"), FEATURE)
	meters = {row.meter for row in plan.usage}
	return {
		row.feature_id
		for row in product.features
		if row.feature_id in approved and (not row.meter or row.meter in meters)
	}
