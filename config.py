"""
config.py — tracked, version-controlled configuration.

Credentials live in .env (git-ignored). POLICY lives here, in code, so it is
reviewable and identical on every machine. Do not move the allowlist to .env.
"""

# ---------------------------------------------------------------------------
# Web fetch allowlist — the ONLY domains the agent may fetch from.
# Enforced in Python (tools/web.py), not by prompt instruction.
# A URL must match one of these hosts exactly, or be a subdomain of one.
# ---------------------------------------------------------------------------
WEB_ALLOWLIST = [
    "servicenow.com",
    "docs.servicenow.com",
    "developer.servicenow.com",
    "community.servicenow.com",
    "support.servicenow.com",
]

# ---------------------------------------------------------------------------
# Agent loop limits
# ---------------------------------------------------------------------------
MAX_STEPS = 8                 # tool calls per question
MAX_CLARIFY_QUESTIONS = 4     # cap on questions asked before planning anyway
MAX_PLAN_STEPS = 12           # cap on steps in a generated research plan

# ---------------------------------------------------------------------------
# Context budgets (chars, not tokens — deliberately conservative for 9B models)
# ---------------------------------------------------------------------------
TRUNCATE_SINGLE_RESULT = 1200   # one tool result rendered into a prompt
MAX_LEDGER_CHARS = 3000         # total ledger index rendered into a prompt
MAX_SUMMARY_CHARS = 400         # per-object compacted summary

# ---------------------------------------------------------------------------
# ServiceNow query limits
# ---------------------------------------------------------------------------
DEFAULT_LIMIT = 50              # rows per listing query
TOO_BROAD_THRESHOLD = 300       # refuse listings larger than this
BULK_FETCH_LIMIT = 200          # max objects one indexing pass will pull

# ---------------------------------------------------------------------------
# Data freshness policy — DELIBERATE DESIGN DECISION, do not "optimize" this.
#
# Instance data (tables, code, ACLs, records) is NEVER cached or reused across
# runs. Every question re-queries the live instance, even if that means many
# API calls. Rationale: instance configuration changes, and a stale answer is
# worse than a slow one.
#
# The SQLite store is per-run WORKING MEMORY only — a place to hold findings
# outside the prompt during one question. Rows are scoped by run_id and are
# never read by a later run.
#
# The only durable knowledge store is knowledge/*.md, which holds concepts that
# do not change over time (what a business rule is, how GlideRecord works).
# Never put instance-specific facts there.
# ---------------------------------------------------------------------------
# Enforcement is structural, not a toggle: every store.py read function requires
# a run_id, so no code path can read another run's rows. There is deliberately
# no "enable caching" switch to flip.
PURGE_RUNS_OLDER_THAN_DAYS = 7            # housekeeping only, not a cache TTL

# Max rounds of clarifying questions before the agent plans with what it has.
MAX_CLARIFY_ROUNDS = 3
