from __future__ import annotations

from collections.abc import Iterator

from slack_sdk import WebClient
from slack_sdk.http_retry.builtin_handlers import RateLimitErrorRetryHandler


def build_client(token: str, max_retry_count: int = 10) -> WebClient:
    client = WebClient(token=token)
    client.retry_handlers.append(RateLimitErrorRetryHandler(max_retry_count=max_retry_count))
    return client


def paginate(method, *, key: str, **params) -> Iterator[dict]:
    cursor = None
    while True:
        resp = method(cursor=cursor, **params) if cursor else method(**params)
        items = resp.get(key) or []
        yield from items
        cursor = (resp.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            return
