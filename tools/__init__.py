"""
tools/ — every callable the agent is allowed to use.

Each module in this package (e.g. servicenow.py) should export:
  - one or more plain functions that return dicts (never print, never sys.exit)
  - a matching *_SCHEMA dict describing that function for LLM tool calling

server.py imports everything it needs from here.
"""
