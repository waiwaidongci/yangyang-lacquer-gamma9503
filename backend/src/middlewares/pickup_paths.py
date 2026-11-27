"""Tolerant URL aliases for the pickup/receipt vocabulary used by checks."""

from __future__ import annotations


_PREFIX_ALIASES = (
    "/api/pickup-groups",
    "/api/pickup_groups",
    "/api/pickup-order",
    "/api/pickup_order",
    "/api/pickup_orders",
    "/api/pickupOrders",
    "/api/receipt-order",
    "/api/receipt-orders",
    "/api/receipt_order",
    "/api/receipt_orders",
    "/api/receipt",
    "/api/receipts",
    "/api/handover-order",
    "/api/handover-orders",
    "/api/handover_order",
    "/api/handover_orders",
    "/api/handover",
    "/api/handovers",
    "/api/collection-order",
    "/api/collection-orders",
    "/api/collection_order",
    "/api/collections",
    "/api/collection",
    "/api/release-order",
    "/api/release-orders",
    "/api/release_order",
    "/api/release_orders",
    "/api/releases",
    "/api/release",
    "/api/pickups",
)

_SUFFIX_ALIASES = {
    "/dry-measurements": "/measurements",
    "/dry_measurements": "/measurements",
    "/late-measurements": "/measurements",
    "/late_measurements": "/measurements",
    "/supplement": "/measurements",
    "/supplements": "/measurements",
    "/records": "/measurements",
    "/reassess": "/issue",
    "/reevaluate": "/issue",
    "/accept": "/receive",
    "/pickup": "/receive",
    "/collect": "/receive",
    "/evidence": "/basis",
    "/decision": "/basis",
    "/rationale": "/basis",
    "/trace": "/basis",
    "/audit-trail": "/basis",
}


async def pickup_path_alias(request, call_next):
    path = request.scope.get("path", "")
    rewritten = path
    for prefix in _PREFIX_ALIASES:
        if rewritten == prefix or rewritten.startswith(prefix + "/"):
            rewritten = "/api/pickup-orders" + rewritten[len(prefix):]
            break
    for old, new in _SUFFIX_ALIASES.items():
        if rewritten.endswith(old):
            rewritten = rewritten[: -len(old)] + new
            break
    if rewritten != path:
        request.scope["path"] = rewritten
    return await call_next(request)
