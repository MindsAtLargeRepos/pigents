"""Web search via the DuckDuckGo Instant Answer API (P4-05, SKL-01)."""
from __future__ import annotations

import json
import urllib.parse
import urllib.request

MANIFEST = {
    "name": "web_search",
    "description": "Search the web and return a list of result snippets.",
    "input_schema": {"query": "str"},
    "output_schema": {"results": "list[str]"},
}


def execute(input_data: dict) -> dict:
    query = str(input_data.get("query", "")).strip()
    if not query:
        return {"error": "query is required"}

    url = (
        "https://api.duckduckgo.com/?q="
        + urllib.parse.quote(query)
        + "&format=json&no_html=1&skip_disambig=1&t=pigents"
    )

    try:
        req = urllib.request.Request(url, headers={"User-Agent": "pigents/1.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode())
    except Exception as exc:
        return {"error": f"Search request failed: {exc}"}

    results: list[str] = []
    if data.get("AbstractText"):
        results.append(data["AbstractText"])

    for topic in data.get("RelatedTopics") or []:
        if isinstance(topic, dict):
            if topic.get("Text"):
                results.append(topic["Text"])
            else:
                for sub in topic.get("Topics") or []:
                    if isinstance(sub, dict) and sub.get("Text"):
                        results.append(sub["Text"])

    return {"results": results[:10]}
