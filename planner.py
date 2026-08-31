"""
planner.py — the clarify gate and the research plan.

Two stages run BEFORE any tool executes:

  1. CLARIFY GATE. The model lists the specific unknowns it would need resolved
     to research the question properly. We do NOT ask it for a confidence
     percentage — models cannot self-report calibrated confidence, and would
     invent a number. Instead we ask for concrete missing facts. If the list is
     non-empty, we ask the user ONE question at a time until it is empty (or the
     question cap is hit).

  2. PLAN. Once nothing is unresolved, the model writes a numbered research plan
     in one shot. Executing a stored checklist is far more reliable for a small
     model than re-deciding the next step while holding many prior results.
"""

import re

from config import MAX_CLARIFY_QUESTIONS, MAX_PLAN_STEPS

# ---------------------------------------------------------------------------
# Stage 1 — clarify gate
# ---------------------------------------------------------------------------

CLARIFY_PROMPT = """You are preparing to research a question against a live ServiceNow instance.

Do NOT answer the question. Do NOT guess. Your only job right now is to decide
whether the question is specific enough to research.

List the specific facts you are MISSING that you would need in order to look
this up. Examples of genuinely missing facts:
- which table the question refers to
- which ServiceNow product or application is meant
- whether they mean configuration, code, or records
- which scope or environment

Do NOT list things you could simply look up with a tool. Only list things that
ONLY THE USER can tell you.

FORMAT — reply with exactly one of these:
READY
or
MISSING: <one short question>
MISSING: <one short question>

If the question is specific enough to start researching, reply with exactly: READY

QUESTION: {question}
{context}

Your reply:"""


def assess_clarity(question, context, call_llm):
    """
    Returns (ready: bool, questions: list[str]).
    call_llm is a function(prompt_text) -> str.
    """
    prompt = CLARIFY_PROMPT.format(question=question, context=context or "")
    raw = call_llm(prompt)

    if re.search(r"\bREADY\b", raw, re.IGNORECASE) and "MISSING:" not in raw.upper():
        return True, []

    questions = []
    for line in raw.splitlines():
        m = re.match(r"^\s*[-*#]?\s*MISSING:\s*(.+)$", line, re.IGNORECASE)
        if m:
            q = m.group(1).strip().strip('"\'`')
            if q:
                questions.append(q)

    if not questions:
        # Model didn't follow the format and didn't say READY. Treat as ready
        # rather than blocking the user behind a malformed gate.
        return True, []

    return False, questions[:MAX_CLARIFY_QUESTIONS]


# ---------------------------------------------------------------------------
# Stage 2 — plan
# ---------------------------------------------------------------------------

PLAN_PROMPT = """You are planning research against a live ServiceNow instance.

AVAILABLE TOOLS:
{tool_catalog}

Write a numbered research plan: the ordered lookups needed to answer the
question. Each step must be ONE tool call in this exact form:

1. TOOL: tool_name arg1 arg2
2. TOOL: tool_name arg1

RULES:
- At most {max_steps} steps. Fewer is better.
- Use only tool names from the list above, spelled exactly.
- If a step needs a sys_id you do not have yet, put the tool that lists them first.
- Do not include steps that reason or summarize — only tool calls.
- No prose before or after the numbered list.

QUESTION: {question}
{context}

Your numbered plan:"""


def build_plan(question, context, tool_catalog, call_llm):
    """
    Returns list of (tool_name, [args]). Empty list means the model produced
    nothing parseable — the caller should proceed without a plan.
    """
    prompt = PLAN_PROMPT.format(
        tool_catalog=tool_catalog,
        question=question,
        context=context or "",
        max_steps=MAX_PLAN_STEPS,
    )
    raw = call_llm(prompt)

    steps = []
    for line in raw.splitlines():
        line = line.strip().lstrip("*-# ").strip()
        # tolerate "1." / "1)" / bare "TOOL:"
        line = re.sub(r"^\d+\s*[.)]\s*", "", line)
        m = re.match(r"^TOOL:\s*[`'\"]?(\w+)[`'\"]?\s*(.*)$", line, re.IGNORECASE)
        if not m:
            continue
        name = m.group(1)
        argstr = m.group(2).strip().strip("()`").replace(",", " ")
        args = [a.strip().strip("'\"`") for a in argstr.split() if a.strip()]
        steps.append((name, args))

    return steps[:MAX_PLAN_STEPS]
