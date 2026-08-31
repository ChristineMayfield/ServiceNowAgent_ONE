"""
server.py — the agent's backend (v4).

Flow per question:
  1. CLARIFY GATE — model lists facts only the user can supply. If any, ask them
     one at a time and stop; the browser sends the answer as the next message.
  2. PLAN — model writes a numbered tool-call checklist in one shot.
  3. EXECUTE — Python runs the plan mechanically. Results go to SQLite, not the
     prompt.
  4. COMPACT — each stored result is summarized to a short ledger line.
  5. ANSWER — model sees the compact ledger (not raw content) plus the question,
     and can request specific full objects or additional lookups.

Key design points:
  - Findings live in store.py (SQLite), scoped by run_id. The prompt only ever
    sees the ledger index, so hundreds of objects can be gathered without
    exceeding a small model's context.
  - NO CACHING of instance data. Every run re-queries live. run_id scoping means
    a previous run's rows are never read back as fact.
  - Web access is allowlisted to ServiceNow domains in Python (tools/web.py).

Run:
    source sn-agent-env/bin/activate
    python3 server.py
"""

import os
import re
import json
import inspect
import requests
from flask import Flask, request, jsonify
from flask_cors import CORS
from dotenv import load_dotenv

import config
import store
from planner import assess_clarity, build_plan
from tools.servicenow import TOOL_REGISTRY as SN_TOOLS
from tools.web import WEB_TOOL_REGISTRY
from tools.knowledge import search_knowledge

load_dotenv()

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
DEFAULT_MODEL = os.environ.get("OLLAMA_MODEL", "phi4")

app = Flask(__name__)
CORS(app)

# ---------------------------------------------------------------------------
# Tool registry: ServiceNow + web + findings-retrieval tools
# ---------------------------------------------------------------------------

# Pending clarification state. Single local user, so module-level is fine.
#   question — the original question being clarified
#   current  — the question currently awaiting an answer
#   queue    — remaining questions from the same batch
#   asked/answers — parallel lists of what's been asked and answered
#   rounds   — how many clarify batches have occurred (capped)
pending = {"question": None, "current": None, "queue": [],
           "asked": [], "answers": [], "rounds": 0}


def _clear_pending():
    pending.update({"question": None, "current": None, "queue": [],
                    "asked": [], "answers": [], "rounds": 0})


# ---------------------------------------------------------------------------
# Findings-retrieval tools. These need the current run_id, which the model must
# not supply, so execute_tool() intercepts them by name and injects it. The
# functions below exist so the catalog shows correct signatures to the model;
# they are never called directly.
# ---------------------------------------------------------------------------

def search_findings(terms):
    """Intercepted in execute_tool — run_id is injected there."""
    raise RuntimeError("search_findings must be called via execute_tool")


def get_finding(object_id):
    """Intercepted in execute_tool — run_id is injected there."""
    raise RuntimeError("get_finding must be called via execute_tool")


FINDINGS_TOOLS = {
    "search_findings": (
        search_findings,
        "Arg: search terms. Searches the summaries of everything gathered so far "
        "in this run and returns matching ledger entries with their object ids. "
        "Use when the ledger is too long to read in full."
    ),
    "get_finding": (
        get_finding,
        "Arg: object id (the #N shown in the ledger). Returns the FULL stored "
        "content of that one object — e.g. a complete business rule script. Use "
        "only for objects you actually need in full."
    ),
}

ALL_TOOLS = {}
ALL_TOOLS.update(SN_TOOLS)
ALL_TOOLS.update(WEB_TOOL_REGISTRY)
ALL_TOOLS.update(FINDINGS_TOOLS)


def build_tool_catalog(tools=None):
    tools = tools or ALL_TOOLS
    lines = []
    for name, (func, desc) in tools.items():
        try:
            params = ", ".join(inspect.signature(func).parameters.keys())
        except (TypeError, ValueError):
            params = ""
        lines.append(f"- {name}({params}) — {desc}")
    return "\n".join(lines)


TOOL_CATALOG = build_tool_catalog()
# The planner should not plan findings-retrieval tools — nothing is stored yet.
PLANNING_CATALOG = build_tool_catalog({**SN_TOOLS, **WEB_TOOL_REGISTRY})


# ---------------------------------------------------------------------------
# LLM plumbing
# ---------------------------------------------------------------------------

def call_ollama(prompt_text, model):
    resp = requests.post(
        f"{OLLAMA_HOST}/api/chat",
        json={
            "model": model,
            "messages": [{"role": "user", "content": prompt_text}],
            "stream": False,
        },
        timeout=300,
    )
    resp.raise_for_status()
    return resp.json().get("message", {}).get("content", "").strip()


def truncate(text, limit=None):
    limit = limit or config.TRUNCATE_SINGLE_RESULT
    if not isinstance(text, str):
        text = json.dumps(text)
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...[truncated, {len(text) - limit} chars omitted]"


# ---------------------------------------------------------------------------
# Tool execution — Python validates; the model only proposes
# ---------------------------------------------------------------------------

def execute_tool(name, args, run_id):
    if name == "search_findings":
        terms = args[0] if args else ""
        return {"matches": store.search_summaries(run_id, terms)}

    if name == "get_finding":
        if not args:
            return {"error": "get_finding needs an object id"}
        raw_id = re.sub(r"[^0-9]", "", str(args[0]))
        if not raw_id:
            return {"error": f"'{args[0]}' is not a valid object id"}
        obj = store.get_object(run_id, int(raw_id))
        if not obj:
            return {"error": f"No object #{raw_id} in this run"}
        return {
            "object_id": obj["id"],
            "type": obj["obj_type"],
            "label": obj["label"],
            "content": truncate(obj["content"], 3000),
        }

    if name not in ALL_TOOLS:
        return {"error": f"Unknown tool '{name}'. Valid: {', '.join(sorted(ALL_TOOLS))}"}

    func = ALL_TOOLS[name][0]
    try:
        sig = inspect.signature(func)
        if len(args) > len(sig.parameters):
            args = args[: len(sig.parameters)]
        return func(*args)
    except TypeError as e:
        return {"error": f"Wrong arguments for {name}: {e}"}
    except Exception as e:
        return {"error": f"{name} failed: {e}"}


# Tools whose FIRST argument is a ServiceNow table name. Used to tag stored
# objects with sn_table so the ledger can group by table. Any tool not listed
# here has its first arg treated as something else (a sys_id, URL, prefix, etc).
TABLE_FIRST_ARG_TOOLS = {
    "get_table_metadata", "list_child_tables", "list_table_columns",
    "list_tables_referencing_table", "list_business_rules", "list_client_scripts",
    "list_ui_policies", "list_ui_actions", "list_legacy_workflows",
    "list_email_notifications", "list_access_controls", "count_records",
    "get_sample_records",
}


def classify_stored(name, args, result):
    """Decide obj_type / obj_key / label / sn_table for storing a tool result."""
    key = f"{name}({' '.join(args)})" if args else name
    first = args[0] if args else None
    sn_table = first if name in TABLE_FIRST_ARG_TOOLS else None

    if name == "get_business_rule_code":
        return "business_rule", first or key, result.get("name"), result.get("table")
    if name == "get_script_include_code":
        return "script_include", first or key, result.get("name"), None
    if name == "fetch_servicenow_page":
        return "web_page", result.get("url") or first or key, result.get("url"), None
    if name == "get_table_metadata":
        return "table", first or key, result.get("label"), sn_table

    return "tool_result", key, name, sn_table


# ---------------------------------------------------------------------------
# Compaction — turn raw stored content into one-line ledger entries
# ---------------------------------------------------------------------------

COMPACT_PROMPT = """Summarize this ServiceNow lookup result in ONE sentence, under {limit} characters.

State the concrete facts: names, counts, totals. If it lists items, say how many
and name the notable ones. If it contains an error, say what failed. Do not add
commentary. Do not exceed one sentence.

TYPE: {obj_type}
LABEL: {label}
CONTENT:
{content}

One-sentence summary:"""


def compact_run(run_id, model, trace):
    """Summarize every not-yet-summarized object in this run."""
    pending_objs = store.get_unsummarized(run_id, limit=config.BULK_FETCH_LIMIT)
    for obj in pending_objs:
        prompt = COMPACT_PROMPT.format(
            limit=config.MAX_SUMMARY_CHARS,
            obj_type=obj["obj_type"],
            label=obj["label"] or "",
            content=truncate(obj["content"], 1500),
        )
        try:
            summary = call_ollama(prompt, model)
        except Exception as e:
            summary = f"(could not summarize: {e})"
        summary = " ".join(summary.split())[: config.MAX_SUMMARY_CHARS]
        store.store_summary(run_id, obj["id"], summary)
    if pending_objs:
        trace.append(f"Compacted {len(pending_objs)} finding(s) into ledger entries.")


# ---------------------------------------------------------------------------
# Answer stage — model sees the LEDGER, never raw bulk content
# ---------------------------------------------------------------------------

ANSWER_PROMPT = """You are answering a ServiceNow research question using findings already gathered.

FINDINGS LEDGER (each line is one gathered object: #id type [table] label: summary):
{ledger}

TOOLS STILL AVAILABLE:
{tool_catalog}

RULES:
- Reply with EXACTLY ONE line, starting with TOOL: or ANSWER:.
- TOOL: tool_name arg1      (to gather more, or to open a finding in full)
- ANSWER: your answer       (when the ledger is sufficient)
- Base the answer ONLY on the ledger and findings. Never invent names or counts.
- Report every relevant item. State totals. If a finding says a list was partial
  or exceeded a limit, say so.
{background}
QUESTION: {question}
{correction}
Your one-line reply:"""


def parse_llm_line(text):
    lines = text.splitlines()
    for idx, raw_line in enumerate(lines):
        line = raw_line.strip().lstrip("*-# ").strip()

        m = re.match(r"^TOOL:\s*[`'\"]?(\w+)[`'\"]?\s*(.*)$", line, re.IGNORECASE)
        if m:
            name = m.group(1)
            argstr = m.group(2).strip().strip("()`").replace(",", " ")
            args = [a.strip().strip("'\"`") for a in argstr.split() if a.strip()]
            return ("tool", name, args)

        m = re.match(r"^ANSWER:\s*(.*)$", line, re.IGNORECASE)
        if m:
            first = m.group(1).strip()
            rest = "\n".join(lines[idx + 1:]).strip()
            answer = (first + "\n" + rest).strip() if rest else first
            answer = answer.strip("`").strip()
            if answer:
                return ("answer", answer, None)

    return ("unparsed", text, None)


# ---------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------

def run_agent(user_message, model, clarify_context="", clarify_round=0):
    """
    Returns (kind, payload, trace) where kind is "answer" or "clarify".
    "clarify" payload is a list of remaining questions to ask.
    """
    trace = []

    def llm(p):
        return call_ollama(p, model)

    # --- Stage 1: clarify gate -------------------------------------------
    if clarify_round < config.MAX_CLARIFY_ROUNDS:
        ready, questions = assess_clarity(user_message, clarify_context, llm)
        if not ready and questions:
            trace.append(f"Needs clarification ({len(questions)} unknown(s)).")
            return "clarify", questions, trace
        trace.append("Question is specific enough to research.")
    else:
        trace.append(f"Clarify cap ({config.MAX_CLARIFY_ROUNDS}) reached; "
                     "researching with what is known.")

    # --- start run + knowledge base (timeless concepts only) --------------
    run_id = store.start_run(user_message, model)
    trace.append(f"run {run_id}")

    kb = search_knowledge(user_message)
    background = ""
    if kb["matches"]:
        background = ("\nBACKGROUND CONCEPTS (general ServiceNow knowledge, NOT "
                      "instance data):\n" + "\n".join(f"- {m['text']}" for m in kb["matches"]) + "\n")

    full_context = (clarify_context + "\n" if clarify_context else "")

    # --- Stage 2: plan ----------------------------------------------------
    plan = build_plan(user_message, full_context, PLANNING_CATALOG, llm)
    store.save_plan(run_id, [f"{n} {' '.join(a)}" for n, a in plan])

    if not plan:
        trace.append("Model produced no parseable plan; answering from lookups only.")
    else:
        trace.append(f"Plan: {len(plan)} step(s).")

    # --- Stage 3: execute the plan mechanically ---------------------------
    for name, args in plan:
        result = execute_tool(name, args, run_id)
        obj_type, obj_key, label, sn_table = classify_stored(name, args, result if isinstance(result, dict) else {})
        store.store_object(run_id, obj_type, obj_key, result, label=label, sn_table=sn_table)
        trace.append(f"TOOL: {name} {' '.join(args)}".strip())

    # --- Stage 4: compact into ledger entries -----------------------------
    compact_run(run_id, model, trace)

    # --- Stage 5: answer, with room for targeted follow-up lookups --------
    correction = ""
    malformed = 0

    for step in range(config.MAX_STEPS):
        ledger = store.render_ledger(run_id, config.MAX_LEDGER_CHARS)
        if not ledger:
            ledger = "(nothing gathered yet)"

        prompt = ANSWER_PROMPT.format(
            ledger=ledger,
            tool_catalog=TOOL_CATALOG,
            background=background,
            question=user_message,
            correction=correction,
        )
        raw = llm(prompt)
        kind, value, args = parse_llm_line(raw)
        print(f"[answer step {step + 1}] {raw[:160]!r} -> {kind}")
        correction = ""

        if kind == "answer":
            store.end_run(run_id)
            trace.append(f"Answered using {store.count_objects(run_id)} finding(s).")
            return "answer", value, trace

        if kind == "tool":
            result = execute_tool(value, args, run_id)
            if value not in ("search_findings", "get_finding"):
                obj_type, obj_key, label, sn_table = classify_stored(
                    value, args, result if isinstance(result, dict) else {})
                store.store_object(run_id, obj_type, obj_key, result,
                                   label=label, sn_table=sn_table)
                compact_run(run_id, model, trace)
            else:
                correction = ("\nRESULT OF YOUR LAST TOOL CALL:\n"
                              + truncate(json.dumps(result), 2000) + "\n")
            trace.append(f"TOOL: {value} {' '.join(args)}".strip())
            continue

        malformed += 1
        correction = (f"\nNOTE: your last reply was invalid: {truncate(raw, 150)!r}\n"
                      "Reply with ONE line starting with TOOL: or ANSWER:\n")
        trace.append(f"Malformed reply {malformed}.")
        if malformed >= 3:
            break

    # --- fallback: summarize the ledger directly ---------------------------
    ledger = store.render_ledger(run_id, config.MAX_LEDGER_CHARS)
    store.end_run(run_id)
    if ledger:
        final = llm(
            "Answer the question using ONLY these findings. Report every relevant "
            "item and state totals. Say plainly if the data is incomplete.\n\n"
            f"QUESTION: {user_message}\n\nFINDINGS:\n{ledger}"
        )
        return "answer", final, trace

    return ("answer",
            "Could not gather any findings for this question. Try naming the "
            "table or product directly.", trace)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route("/chat", methods=["POST"])
def chat():
    body = request.get_json(silent=True) or {}
    user_message = body.get("message", "").strip()
    model = body.get("model", "").strip() or DEFAULT_MODEL

    if not user_message:
        return jsonify({"error": "Missing 'message' in request body"}), 400

    # --- Mid-clarification: this message answers the question we just asked ---
    if pending["question"]:
        pending["asked"].append(pending["current"])
        pending["answers"].append(user_message)

        # Still have queued questions from the same batch? Ask the next one.
        if pending["queue"]:
            nxt = pending["queue"].pop(0)
            pending["current"] = nxt
            return jsonify({"response": nxt, "awaiting_answer": True,
                            "trace": [f"Clarifying ({len(pending['asked'])} answered)."]})

        # Batch exhausted — research with everything gathered.
        original = pending["question"]
        context = "CLARIFICATIONS FROM USER:\n" + "\n".join(
            f"- Q: {q}  A: {a}" for q, a in zip(pending["asked"], pending["answers"])
        )
        rounds = pending["rounds"] + 1

        try:
            kind, payload, trace = run_agent(original, model,
                                             clarify_context=context,
                                             clarify_round=rounds)
        except Exception as e:
            _clear_pending()
            return jsonify({"error": str(e)}), 500

        if kind == "clarify":
            pending["rounds"] = rounds
            pending["queue"] = list(payload[1:])
            pending["current"] = payload[0]
            return jsonify({"response": payload[0], "trace": trace,
                            "awaiting_answer": True})

        _clear_pending()
        return jsonify({"response": payload, "trace": trace})

    # --- Fresh question ---
    try:
        kind, payload, trace = run_agent(user_message, model)
    except Exception as e:
        return jsonify({"error": str(e)}), 500

    if kind == "clarify":
        pending.update({
            "question": user_message,
            "queue": list(payload[1:]),
            "current": payload[0],
            "asked": [],
            "answers": [],
            "rounds": 0,
        })
        return jsonify({"response": payload[0], "trace": trace,
                        "awaiting_answer": True})

    return jsonify({"response": payload, "trace": trace})


@app.route("/tools", methods=["GET"])
def tools_route():
    return jsonify({
        "count": len(ALL_TOOLS),
        "servicenow": len(SN_TOOLS),
        "web": len(WEB_TOOL_REGISTRY),
        "tools": {n: d for n, (_, d) in ALL_TOOLS.items()},
        "web_allowlist": config.WEB_ALLOWLIST,
    })


@app.route("/reset", methods=["POST"])
def reset():
    _clear_pending()
    purged = store.purge_old_runs()
    return jsonify({"status": "cleared", "old_runs_purged": purged})


@app.route("/health", methods=["GET"])
def health():
    ollama_ok = False
    try:
        r = requests.get(f"{OLLAMA_HOST}/", timeout=3)
        ollama_ok = r.status_code == 200
    except requests.RequestException:
        ollama_ok = False

    return jsonify({
        "server": "ok",
        "ollama": "ok" if ollama_ok else "unreachable",
        "default_model": DEFAULT_MODEL,
        "tool_count": len(ALL_TOOLS),
        "awaiting_clarification": bool(pending["question"]),
    })


if __name__ == "__main__":
    store.init_db()
    app.run(host="127.0.0.1", port=5050, debug=True)
