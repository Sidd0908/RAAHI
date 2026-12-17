"""Thin AWS API Gateway HTTP API v2 Lambda handler for Person 2 endpoints."""

from __future__ import annotations

import base64
from typing import Any

from raahi.api.router import dispatch_request
from raahi.api.service import RaahiApiService


def handler(
    event: dict[str, Any],
    context: Any = None,
    *,
    service: RaahiApiService | None = None,
) -> dict[str, Any]:
    """Handle API Gateway HTTP API v2 events without embedding business logic."""
    req_ctx = event.get("requestContext", {})
    http_info = req_ctx.get("http", {})
    method = http_info.get("method") or event.get("httpMethod") or "GET"
    path = event.get("rawPath") or http_info.get("path") or event.get("path") or "/"
    query_params = event.get("queryStringParameters") or {}

    raw_body = event.get("body")
    if raw_body and event.get("isBase64Encoded"):
        body: bytes | str | None = base64.b64decode(raw_body)
    else:
        body = raw_body

    response = dispatch_request(
        method,
        path,
        query_params=query_params,
        body=body,
        service=service,
    )
    return {
        "statusCode": response.status_code,
        "headers": response.headers,
        "body": "" if response.status_code == 204 else response.to_json(),
    }
