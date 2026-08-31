# SN Agent

## Purpose

A local agent that answers ServiceNow questions for a solution consultant, by
inspecting a live ServiceNow instance's metadata and code — using local LLMs
via Ollama, read-only, never writing to ServiceNow.

Driving use case: questions the public documentation doesn't answer, where the
truth lives in the instance itself. Examples:
- Which tables and code objects are shared between two out-of-box products
  (e.g. ITSM vs IRM)?
- What business rules already exist on a table, and what do they actually do?
- What are the real column names on a table, before writing code against it?
- Which existing scripts use a given API pattern?

Models (gemma2, phi4) were chosen because they are open models a client could
also run locally, not because they are technically ideal — this constraint
shapes several architecture decisions below.

## What This Is NOT

- Cannot write, modify, or delete anything in ServiceNow. Every tool is GET-only.
- Does not use Ollama's native `tools` parameter — gemma2 and phi4 do not
  support it (both return `"does not support tools"`). Tool calling is done via
  a text protocol parsed in Python.
- Not a code generator yet. It can read and report on existing code; drafting
  new code from gathered context is not implemented.

---

## Architecture (v3 — multi-step loop)

```
Browser (agent-chat.html)
      |  POST /chat {message, model}
      v
server.py  (Flask, runs continuously on 127.0.0.1:5050)
      |
      |  search_knowledge(question)  -> injected once as background context
      |
      |  LOOP, up to MAX_STEPS (6):
      |    1. Build prompt: protocol + tool catalog + question + findings so far
      |    2. LLM replies with ONE line:
      |         "TOOL: tool_name arg1 arg2"   or   "ANSWER: ..."
      |    3. Python parses the line (regex, forgiving)
      |    4. Python validates the tool name against TOOL_REGISTRY
      |         - unregistered name  -> error fed back, loop continues
      |         - duplicate call     -> skipped with a nudge, loop continues
      |    5. Python executes the tool, truncates the result, appends to findings
      |    6. Repeat until ANSWER, or MAX_STEPS exhausted
      |
      |  If steps run out with findings gathered: one final summarize call.
      v
Ollama (localhost:11434)  +  ServiceNow REST Table API
```

Response to the browser is `{"response": <answer>, "trace": [<tool calls>]}`.
The page renders the trace above each answer so you can see what was actually
queried rather than trusting the summary.

There is also a separate, simpler page `ollama-chat.html` that talks directly
to Ollama with no backend and no tools — unrelated to the agent, kept for
plain chat.

---

## Architecture Decisions

### 1. The LLM proposes tools; Python validates and executes
An earlier version had Python decide tool use via a keyword list. That does not
scale past a handful of tools — with 25, keyword overlap misroutes constantly,
and questions phrased unexpectedly fall through silently.

So the LLM now chooses the tool. The guardrail is that it can only *propose*:
`execute_tool()` rejects any name not in `TOOL_REGISTRY`, so the model cannot
invent a tool, and cannot reach anything that isn't a registered read-only
function. Python remains the only thing that executes.

### 2. Tool calling via text protocol, not native tool support
Because gemma2/phi4 reject Ollama's `tools` parameter, the model is instructed
to reply with exactly one line: `TOOL: name args` or `ANSWER: text`.
`parse_llm_line()` scans all lines (models often add stray markdown) and
tolerates parens, quotes, and commas the model may add.

**Known weakness:** small non-tool-tuned models are unreliable at multi-step
protocol adherence. Expect occasional malformed replies, skipped steps, or
premature answers. The tool trace and Terminal logs exist because of this —
verify rather than trust.

### 3. The tool catalog is generated from the registry
`build_tool_catalog()` reads `TOOL_REGISTRY` and `inspect.signature()` at
startup to build the tool list shown to the LLM. The prompt therefore cannot
drift out of sync with the tools that actually exist. Adding a tool to the
registry automatically exposes it to the model.

### 4. No system role in LLM calls
gemma2 was observed to ignore or under-weight a separate `system` role message
(extraction returned "NONE" for text that clearly contained the answer). All
instructions are folded into the user turn instead.

### 5. Result size is aggressively constrained
A local 9B model on a laptop stalls badly on large prompts. Earlier, unbounded
results (500-row queries, 4000-char truncation, cumulative findings) made each
step slower until the loop appeared frozen. Current limits:

| Control | Value | Where |
|---|---|---|
| Default query limit | 50 rows | `DEFAULT_LIMIT`, `tools/servicenow.py` |
| Per-result truncation | 1200 chars | `truncate()`, `server.py` |
| Total findings budget | 4000 chars | `MAX_GATHERED_CHARS`, `server.py` |
| Max tool calls per question | 6 | `MAX_STEPS`, `server.py` |
| Too-broad refusal threshold | 300 matches | `TOO_BROAD_THRESHOLD`, `tools/servicenow.py` |

`build_findings()` renders findings newest-first and stops at the budget, so the
prompt cannot grow without bound as steps accumulate.

List tools return bare strings (e.g. `"incident_task"`, `"incident.caller_id"`)
rather than full row dicts, to keep payloads small.

### 6. Every result reports its own completeness
`_query()` reads ServiceNow's `X-Total-Count` header, so results include
`total_matches`, `returned`, and `complete: true|false`. The prompt requires
the model to state when a list is partial and give the total. This exists
because the model was previously observed presenting a truncated list as if it
were the complete answer.

### 7. Broad queries are refused, not truncated
Some lookups are legitimately enormous in any real instance — e.g. every table
referencing `sys_user` or `cmdb_ci`. Above `TOO_BROAD_THRESHOLD`, tools return
`{"error": "Too broad: N match...", "hint": ...}` naming a narrower alternative,
instead of returning a misleading partial list. The prompt instructs the model
not to retry these.

### 8. Duplicate tool calls are skipped
If the model proposes a call identical to one already made, `run_agent()` skips
execution and feeds back a note telling it to try something different or
answer. Prevents a confused model from burning all steps re-running the same
expensive query.

### 9. GET-only, enforced in code
`_get()` in `tools/servicenow.py` is the only function that makes an HTTP
request, and it only ever calls `requests.get`. No code path anywhere in
`tools/` constructs POST/PUT/PATCH/DELETE. This is independent of ServiceNow-side
permissions — a second layer, not a substitute for them.

### 10. ServiceNow role: `admin` + `snc_read_only`
The integration user (`svc.readonly.agent`) holds both. `snc_read_only` is
documented to block writes platform-wide regardless of other roles.

**Not verified:** a direct PATCH/POST test against the Table API to confirm
this block has not been run. Do this before relying on it as the sole
write-safety guarantee.

**Known ACL gap:** reading `sys_package` directly returns
`403 / "Failed API level ACL Validation"` on this instance, even with admin.
`sys_db_object`, `sys_dictionary`, `sys_scope`, and actual record data all read
fine. Consequences:
- `get_table_metadata` returns `package_sys_id` but cannot resolve the package name
- `list_installed_packages` will error and returns a note pointing to the fallback
- `list_tables_by_name_prefix` exists specifically as that fallback, since
  ServiceNow products use consistent table-name prefixes (`sn_risk_`,
  `sn_compliance_`, etc.)

To fix on the ServiceNow side: log in as admin > System Security > Access
Control (ACL), filter Table = `sys_package`, Operation = `read`, and inspect
Requires Role plus any Condition/Script.

### 11. Knowledge base: local files, keyword search, injected once
`knowledge/*.md` holds original (not copied) concise reference notes on
ServiceNow concepts across 10 category files. `tools/knowledge.py` does plain
keyword/substring scoring against bullet lines — no embeddings, no semantic
search.

Retrieval runs once per question and is injected as *background context only*,
explicitly labelled as not live data. It informs how the model interprets the
question; it is never presented as instance fact.

**Content is a skeleton** — a handful of bullets per file, not comprehensive.
Intended to grow as real gaps surface.

### 12. Conversation memory is minimal
`conversation_history` is a list in `server.py` capped at 20 messages, shared
globally (no session separation — single local user). It is recorded but **not
currently fed into the agent loop** — each question is researched from scratch.
Lost on server restart.

### 13. Model is chosen per-request from the browser
The page sends `{"message": ..., "model": ...}`. `.env`'s `OLLAMA_MODEL` is
only a fallback when the page sends none. Switching models needs no restart.

---

## File Structure

```
sn-agent/
├── .env                     # SN_USER, SN_PASS, SN_INSTANCE, OLLAMA_HOST, OLLAMA_MODEL — never commit
├── .env.example             # template with placeholders
├── .gitignore               # excludes .env and sn-agent-env/
├── README.md
├── requirements.txt         # flask, flask-cors, requests, python-dotenv
├── server.py                # Flask backend + the agent loop
├── agent-chat.html          # browser UI for the agent (shows tool trace)
├── ollama-chat.html         # separate direct-to-Ollama chat, no tools
├── sn-agent-env/            # virtual environment (not committed)
├── knowledge/               # reference notes, searched by tools/knowledge.py
│   ├── 01_data_model.md
│   ├── 02_server_code_objects.md
│   ├── 03_client_code_objects.md
│   ├── 04_server_apis.md
│   ├── 05_client_apis.md
│   ├── 06_integration_apis.md
│   ├── 07_security.md
│   ├── 08_app_structure.md
│   ├── 09_ui_framework.md
│   └── 10_automation.md
└── tools/
    ├── __init__.py
    ├── servicenow.py        # 25 read-only tools + TOOL_REGISTRY
    └── knowledge.py         # search_knowledge()
```

`knowledge/` must sit at the project root, as a sibling of `tools/` — not
inside it. `tools/knowledge.py` resolves it via `../knowledge`.

---

## `server.py` — Functions

| Function | Purpose | LLM? |
|---|---|---|
| `build_tool_catalog()` | renders `TOOL_REGISTRY` + signatures into the prompt text | No |
| `call_ollama(prompt, model)` | one plain chat call to Ollama | Yes |
| `parse_llm_line(text)` | extracts `("tool", name, args)` / `("answer", text)` / `("unparsed", raw)` | No |
| `execute_tool(name, args)` | validates against registry, trims excess args, executes | No |
| `truncate(text, limit)` | caps one tool result | No |
| `build_findings(gathered)` | renders findings newest-first within the char budget | No |
| `run_agent(message, model)` | the loop; returns `(answer, trace)` | — |
| `add_to_history(role, content)` | appends to capped conversation memory | No |

### HTTP endpoints

| Route | Method | Purpose |
|---|---|---|
| `/chat` | POST | `{message, model}` → `{response, trace}` |
| `/tools` | GET | lists all registered tools + descriptions (debugging) |
| `/reset` | POST | clears conversation memory |
| `/health` | GET | server status, Ollama reachability, default model, tool count |

---

## `tools/servicenow.py` — 25 Tools

All are GET-only, return dicts, and return `{"error": ...}` rather than raising.
`TOOL_REGISTRY` maps tool name → `(function, description)`. **Registry keys match
function names exactly** — keep it that way when adding tools.

**Table structure**
- `get_table_metadata(table_name)` — label, what it extends, scope, package sys_id
- `list_child_tables(table_name)` — tables inheriting from it
- `list_table_columns(table_name)` — columns, types, reference targets
- `list_tables_referencing_table(table_name)` — tables pointing at it

**Products / packages / scopes**
- `list_installed_packages(name_contains)` — products + sys_ids (often ACL-blocked)
- `list_application_scopes(name_contains)` — app namespaces
- `list_tables_in_package(package_sys_id)` — tables a package owns
- `list_tables_in_scope(scope_name)` — tables in a scope
- `list_tables_by_name_prefix(prefix)` — tables by name prefix (ACL fallback)

**Server-side code**
- `list_business_rules(table_name, name_contains)` — metadata only
- `get_business_rule_code(sys_id)` — full detail incl. script body
- `search_script_bodies(search_text, object_type)` — search inside script code
- `list_script_includes(name_contains)` — metadata only
- `get_script_include_code(sys_id)` — full detail incl. script body

**Client-side code**
- `list_client_scripts(table_name)`
- `list_ui_policies(table_name)`
- `list_ui_actions(table_name)`

**Automation**
- `list_flow_designer_flows(name_contains)`
- `list_legacy_workflows(table_name)`
- `list_scheduled_jobs(name_contains)`
- `list_email_notifications(table_name)`

**Security**
- `list_access_controls(table_name, operation)`
- `list_roles(name_contains)`

**Records**
- `count_records(table_name, filter_query)` — reads `X-Total-Count`, no rows downloaded
- `get_sample_records(table_name, filter_query, limit)` — a few real rows (max 5)

### Internal helpers
- `_check_config()` — validates env vars, returns error dict
- `_get(path, params)` — the only HTTP call; GET only
- `_query(table, query, fields, limit)` — returns `(records, total_count, error)`
- `_too_broad(total, what, hint)` — standard refusal payload
- `_flat(value)` — flattens reference-field dicts to their value

---

## Setup (one-time)

```bash
cd sn-agent
python3 -m venv sn-agent-env
source sn-agent-env/bin/activate
pip install -r requirements.txt
cp .env.example .env    # then edit .env with real SN_USER / SN_PASS / SN_INSTANCE
```

## Running (every session)

```bash
# 1. Ollama — OLLAMA_ORIGINS=* is required for the browser page to reach it
curl http://localhost:11434/          # check
OLLAMA_ORIGINS=* ollama serve         # if not running

# 2. Backend
cd sn-agent
source sn-agent-env/bin/activate
python3 server.py

# 3. Open agent-chat.html in a browser; confirm both status dots are green
```

The page's "Need help?" button repeats these commands and covers the common
CORS failure (dots green but model dropdown says "Could not load models").

Watch the Terminal running `server.py` while testing — it logs each step's raw
LLM reply and each executed tool call, which is the fastest way to see whether
the model followed the protocol.

---

## Known Gaps / Next Steps

1. **`sys_package` ACL block unresolved** — package-name resolution and
   `list_installed_packages` fail. Fix ServiceNow-side, or keep using
   `list_tables_by_name_prefix`.
2. **No table allow-list** — tool arguments are unconstrained; any table name the
   model produces will be attempted. Acceptable for personal read-only use;
   should be added before wider use.
3. **`snc_read_only` write-block unverified** — run a live PATCH/POST test.
4. **Conversation memory is not used by the loop** — `conversation_history` is
   recorded but never fed in, so follow-up questions ("what about those tables?")
   have no context and will be researched from scratch or misinterpreted.
5. **No code generation** — the agent reports on existing code but does not draft
   new business rules / script includes from gathered context.
6. **Knowledge base is a skeleton** with keyword-only search; semantically
   phrased questions may miss relevant notes.
7. **Small-model protocol reliability** — gemma2/phi4 will sometimes reply
   malformed, answer prematurely, or summarize a list instead of reporting it.
   Mitigated by prompt rules, completeness flags, and the visible trace, but not
   eliminated. A tool-calling-native model would remove this class of problem.
8. **Context limits are tuned by guess, not measurement** — the 50-row /
   1200-char / 4000-char / 6-step values were chosen to stop observed stalling on
   a MacBook Air. They have not been benchmarked and may need adjusting per model
   and machine.

---

## Adding a Tool

1. Write the function in `tools/servicenow.py` (or a new module for a new domain).
   It must: use `_query()` or `_get()` (GET only), return a dict, return
   `{"error": ...}` on failure, never `print()` or `sys.exit()`.
2. Use `_query()`'s `total_count` to include `total_matches` / `returned` /
   `complete` in the result, and call `_too_broad()` above the threshold.
3. Keep the payload small — return names/strings, not full row dicts.
4. Add it to `TOOL_REGISTRY` with the key **matching the function name exactly**.
5. Write the description in the standard shape: what args to pass (and which are
   optional), what it returns, when to use it, and which tool to call first if it
   needs a sys_id.
6. Nothing else is needed — the prompt catalog is generated from the registry.
7. Test manually first: `python3 tools/servicenow.py <tool_name> <args>` (run
   with no args to list all tools).
