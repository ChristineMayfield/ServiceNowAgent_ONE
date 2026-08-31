"""
Knowledge base search — searches the local knowledge/ folder (ServiceNow
reference notes) by keyword. No LLM, no external calls — just reads local files.
"""

import os
import re

KNOWLEDGE_DIR = os.path.join(os.path.dirname(__file__), "..", "knowledge")


def _load_bullets():
    """Read every .md file in knowledge/, return list of (source_file, bullet_text)."""
    entries = []
    if not os.path.isdir(KNOWLEDGE_DIR):
        return entries

    for filename in sorted(os.listdir(KNOWLEDGE_DIR)):
        if not filename.endswith(".md"):
            continue
        path = os.path.join(KNOWLEDGE_DIR, filename)
        with open(path, "r") as f:
            for line in f:
                line = line.strip()
                if line.startswith("- "):
                    entries.append((filename, line[2:]))
    return entries


def search_knowledge(query: str, max_results: int = 5) -> dict:
    """
    Keyword search across the local knowledge base.

    Args:
        query: free-text search terms, e.g. "GlideRecord query"
        max_results: cap on number of matching bullets returned

    Returns:
        dict with "matches": list of {"source": filename, "text": bullet}
    """
    words = [w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) > 2]
    if not words:
        return {"matches": []}

    entries = _load_bullets()
    scored = []
    for source, text in entries:
        lowered = text.lower()
        score = sum(1 for w in words if w in lowered)
        if score > 0:
            scored.append((score, source, text))

    scored.sort(key=lambda x: x[0], reverse=True)
    top = scored[:max_results]

    return {
        "matches": [{"source": s, "text": t} for _, s, t in top]
    }


SEARCH_KNOWLEDGE_SCHEMA = {
    "type": "function",
    "function": {
        "name": "search_knowledge",
        "description": (
            "Search local ServiceNow reference notes (data model, APIs, code "
            "object types). Use for 'how does X work' or 'what is Y' questions "
            "about ServiceNow concepts — not for live instance data."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search terms, e.g. 'GlideRecord query methods'",
                }
            },
            "required": ["query"],
        },
    },
}


if __name__ == "__main__":
    import sys
    import json

    q = " ".join(sys.argv[1:]) or "GlideRecord"
    print(json.dumps(search_knowledge(q), indent=2))
