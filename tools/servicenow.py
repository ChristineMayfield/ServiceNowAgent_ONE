"""
ServiceNow read-only tools.

Design rules for every function here:
  - GET requests only. No function constructs POST/PUT/PATCH/DELETE.
  - Returns a dict. Never print(), never sys.exit().
  - Returns {"error": ...} on failure rather than raising.
  - No table allow-list is enforced yet (see README known gaps).
"""

import os
import requests

SN_USER = os.environ.get("SN_USER")
SN_PASS = os.environ.get("SN_PASS")
SN_INSTANCE = os.environ.get("SN_INSTANCE")

AUTH = (SN_USER, SN_PASS)
HEADERS = {"Accept": "application/json"}

import sys as _sys
_sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from config import DEFAULT_LIMIT, TOO_BROAD_THRESHOLD  # noqa: E402


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _check_config():
    """Returns an error dict if required config is missing, else None."""
    missing = [
        name for name, val in
        [("SN_USER", SN_USER), ("SN_PASS", SN_PASS), ("SN_INSTANCE", SN_INSTANCE)]
        if not val
    ]
    if missing:
        return {"error": f"Missing required config: {', '.join(missing)}. Check your .env file."}
    return None


def _get(path, params=None):
    """GET only. path is a table path like 'sys_db_object' or a full URL."""
    url = path if path.startswith("http") else f"{SN_INSTANCE}/api/now/table/{path}"
    resp = requests.get(url, auth=AUTH, headers=HEADERS, params=params, timeout=60)
    resp.raise_for_status()
    return resp


def _query(table, query, fields=None, limit=DEFAULT_LIMIT):
    """
    Run an encoded query against a table.
    Returns (records, total_count, error_dict). Only error OR records is meaningful.
    total_count is the TRUE total matching in the instance, which may exceed
    len(records) when the limit truncated the result.
    """
    config_error = _check_config()
    if config_error:
        return None, 0, config_error

    params = {"sysparm_query": query, "sysparm_limit": limit}
    if fields:
        params["sysparm_fields"] = ",".join(fields)

    try:
        resp = _get(table, params=params)
    except requests.HTTPError as e:
        return None, 0, {"error": f"{e} (table: {table})"}
    except requests.RequestException as e:
        return None, 0, {"error": f"Request failed: {e}"}

    total = resp.headers.get("X-Total-Count")
    try:
        total = int(total) if total is not None else len(resp.json().get("result", []))
    except (TypeError, ValueError):
        total = len(resp.json().get("result", []))

    return resp.json().get("result", []), total, None


def _too_broad(total, what, hint):
    """Standard refusal payload when a listing would be uselessly large."""
    return {
        "error": f"RESULT_SET_EXCEEDS_LIMIT: {total} {what} match this query, "
                 f"which is more than can be returned.",
        "hint": hint,
        "total_matches": total,
    }


def _flat(value):
    """Reference fields come back as dicts; flatten to their value."""
    return value.get("value") if isinstance(value, dict) else value


# ---------------------------------------------------------------------------
# 1. Table / schema discovery
# ---------------------------------------------------------------------------

def get_table_metadata(table_name: str) -> dict:
    """One table's definition. Does not resolve sys_package (often ACL-blocked)."""
    records, _, error = _query("sys_db_object", f"name={table_name}", limit=1)
    if error:
        return error
    if not records:
        return {"error": f"No table found named '{table_name}'"}

    r = records[0]
    return {
        "table": table_name,
        "label": r.get("label"),
        "extends": _flat(r.get("super_class")),
        "scope": _flat(r.get("sys_scope")),
        "package_sys_id": _flat(r.get("sys_package")),
        "is_extendable": r.get("is_extendable"),
    }


def list_child_tables(table_name: str) -> dict:
    """Tables that inherit from the given table."""
    parent, _, error = _query("sys_db_object", f"name={table_name}", limit=1)
    if error:
        return error
    if not parent:
        return {"error": f"No table found named '{table_name}'"}

    parent_sys_id = parent[0].get("sys_id")
    children, total, error = _query(
        "sys_db_object",
        f"super_class={parent_sys_id}",
        fields=["name", "label"],
    )
    if error:
        return error
    if total > TOO_BROAD_THRESHOLD:
        return _too_broad(total, "child tables",
                          "This table has a very large hierarchy. Ask about a more "
                          "specific parent table instead.")

    return {
        "parent_table": table_name,
        "total_matches": total,
        "returned": len(children),
        "complete": total <= len(children),
        "children": [c.get("name") for c in children],
    }


def list_table_columns(table_name: str) -> dict:
    """Columns defined directly on a table (not inherited from parents)."""
    records, total, error = _query(
        "sys_dictionary",
        f"name={table_name}^elementISNOTEMPTY",
        fields=["element", "column_label", "internal_type", "reference", "mandatory"],
        limit=150,
    )
    if error:
        return error

    return {
        "table": table_name,
        "total_matches": total,
        "returned": len(records),
        "complete": total <= len(records),
        "columns": [
            {
                "name": f.get("element"),
                "type": _flat(f.get("internal_type")),
                "references": _flat(f.get("reference")) or None,
            }
            for f in records
        ],
    }


def list_tables_referencing_table(table_name: str) -> dict:
    """Tables with a reference column pointing at the given table."""
    records, total, error = _query(
        "sys_dictionary",
        f"reference={table_name}",
        fields=["name", "element"],
    )
    if error:
        return error
    if total > TOO_BROAD_THRESHOLD:
        return _too_broad(
            total, "reference columns",
            f"'{table_name}' is referenced almost everywhere (e.g. sys_user, "
            "cmdb_ci). Narrow the question to a specific table or product area."
        )

    return {
        "referenced_table": table_name,
        "total_matches": total,
        "returned": len(records),
        "complete": total <= len(records),
        "referencing": [f"{r.get('name')}.{r.get('element')}" for r in records],
    }


def list_installed_packages(name_contains: str = "") -> dict:
    """Installed products/applications. Often ACL-blocked."""
    query = f"nameLIKE{name_contains}" if name_contains else ""
    records, total, error = _query(
        "sys_package", query, fields=["name", "source", "version", "sys_id"]
    )
    if error:
        return {
            "error": error["error"],
            "note": ("sys_package is likely ACL-restricted on this instance. "
                     "Use list_tables_by_name_prefix instead."),
        }
    if total > TOO_BROAD_THRESHOLD:
        return _too_broad(total, "packages", "Pass a name substring to filter.")

    return {
        "filter": name_contains or "(all)",
        "total_matches": total,
        "returned": len(records),
        "complete": total <= len(records),
        "packages": [
            {"name": p.get("name"), "sys_id": p.get("sys_id")} for p in records
        ],
    }


def list_application_scopes(name_contains: str = "") -> dict:
    """Application scopes (namespaces)."""
    query = f"nameLIKE{name_contains}" if name_contains else ""
    records, total, error = _query(
        "sys_scope", query, fields=["name", "scope", "sys_id"]
    )
    if error:
        return error
    if total > TOO_BROAD_THRESHOLD:
        return _too_broad(total, "scopes", "Pass a name substring to filter.")

    return {
        "filter": name_contains or "(all)",
        "total_matches": total,
        "returned": len(records),
        "complete": total <= len(records),
        "scopes": [
            {"name": s.get("name"), "scope": s.get("scope"), "sys_id": s.get("sys_id")}
            for s in records
        ],
    }


def list_tables_in_package(package_sys_id: str) -> dict:
    """Tables owned by a package sys_id."""
    records, total, error = _query(
        "sys_db_object", f"sys_package={package_sys_id}", fields=["name", "label"]
    )
    if error:
        return error
    if total > TOO_BROAD_THRESHOLD:
        return _too_broad(total, "tables",
                          "This package owns too many tables to list. Use "
                          "list_tables_by_name_prefix with a narrower prefix.")

    return {
        "package_sys_id": package_sys_id,
        "total_matches": total,
        "returned": len(records),
        "complete": total <= len(records),
        "tables": [t.get("name") for t in records],
    }


def list_tables_in_scope(scope_name: str) -> dict:
    """Tables in a given scope. 'global' is refused as too broad."""
    records, total, error = _query(
        "sys_db_object", f"sys_scope.scope={scope_name}", fields=["name", "label"]
    )
    if error:
        return error
    if total > TOO_BROAD_THRESHOLD:
        return _too_broad(total, "tables",
                          f"Scope '{scope_name}' contains too many tables (global "
                          "holds thousands). Use list_tables_by_name_prefix instead.")

    return {
        "scope": scope_name,
        "total_matches": total,
        "returned": len(records),
        "complete": total <= len(records),
        "tables": [t.get("name") for t in records],
    }


def list_tables_by_name_prefix(prefix: str) -> dict:
    """Tables whose name starts with a prefix."""
    records, total, error = _query(
        "sys_db_object", f"nameSTARTSWITH{prefix}", fields=["name", "label"]
    )
    if error:
        return error
    if total > TOO_BROAD_THRESHOLD:
        return _too_broad(total, "tables",
                          f"Prefix '{prefix}' matches too many tables. Use a longer, "
                          "more specific prefix.")

    return {
        "prefix": prefix,
        "total_matches": total,
        "returned": len(records),
        "complete": total <= len(records),
        "tables": [t.get("name") for t in records],
    }


def list_business_rules(table_name: str = "", name_contains: str = "") -> dict:
    """Business rules, metadata only."""
    clauses = []
    if table_name:
        clauses.append(f"collection={table_name}")
    if name_contains:
        clauses.append(f"nameLIKE{name_contains}")
    query = "^".join(clauses)

    records, total, error = _query(
        "sys_script", query,
        fields=["name", "collection", "when", "order", "active", "sys_id"],
    )
    if error:
        return error
    if total > TOO_BROAD_THRESHOLD:
        return _too_broad(total, "business rules",
                          "Pass a table name and/or name substring to filter.")

    return {
        "table_filter": table_name or "(any)",
        "total_matches": total,
        "returned": len(records),
        "complete": total <= len(records),
        "rules": [
            {"name": r.get("name"), "table": r.get("collection"),
             "when": r.get("when"), "active": r.get("active"), "sys_id": r.get("sys_id")}
            for r in records
        ],
    }


def get_business_rule_code(sys_id: str) -> dict:
    """One business rule including its script body."""
    records, _, error = _query("sys_script", f"sys_id={sys_id}", limit=1)
    if error:
        return error
    if not records:
        return {"error": f"No business rule found with sys_id '{sys_id}'"}

    r = records[0]
    return {
        "name": r.get("name"),
        "table": r.get("collection"),
        "when": r.get("when"),
        "order": r.get("order"),
        "active": r.get("active"),
        "condition": r.get("filter_condition"),
        "script": r.get("script"),
    }


def search_script_bodies(search_text: str, object_type: str = "business_rule") -> dict:
    """Search inside script bodies of code objects."""
    table_map = {
        "business_rule": ("sys_script", ["name", "collection", "when", "sys_id"]),
        "script_include": ("sys_script_include", ["name", "api_name", "sys_id"]),
        "client_script": ("sys_script_client", ["name", "table", "type", "sys_id"]),
        "ui_action": ("sys_ui_action", ["name", "table", "sys_id"]),
    }
    if object_type not in table_map:
        return {"error": f"object_type must be one of: {', '.join(table_map)}"}

    table, fields = table_map[object_type]
    records, total, error = _query(table, f"scriptLIKE{search_text}", fields=fields)
    if error:
        return error

    return {
        "search_text": search_text,
        "object_type": object_type,
        "total_matches": total,
        "returned": len(records),
        "complete": total <= len(records),
        "matches": records,
    }


def list_script_includes(name_contains: str = "") -> dict:
    """Script includes, metadata only."""
    query = f"nameLIKE{name_contains}" if name_contains else ""
    records, total, error = _query(
        "sys_script_include", query,
        fields=["name", "api_name", "active", "client_callable", "sys_id"],
    )
    if error:
        return error
    if total > TOO_BROAD_THRESHOLD:
        return _too_broad(total, "script includes", "Pass a name substring to filter.")

    return {
        "filter": name_contains or "(all)",
        "total_matches": total,
        "returned": len(records),
        "complete": total <= len(records),
        "script_includes": [
            {"name": s.get("name"), "api_name": s.get("api_name"), "sys_id": s.get("sys_id")}
            for s in records
        ],
    }


def get_script_include_code(sys_id: str) -> dict:
    """One script include including its script body."""
    records, _, error = _query("sys_script_include", f"sys_id={sys_id}", limit=1)
    if error:
        return error
    if not records:
        return {"error": f"No script include found with sys_id '{sys_id}'"}

    r = records[0]
    return {
        "name": r.get("name"),
        "api_name": r.get("api_name"),
        "client_callable": r.get("client_callable"),
        "script": r.get("script"),
    }


def list_client_scripts(table_name: str = "") -> dict:
    """Client scripts, metadata only."""
    query = f"table={table_name}" if table_name else ""
    records, total, error = _query(
        "sys_script_client", query,
        fields=["name", "table", "type", "active", "sys_id"],
    )
    if error:
        return error
    if total > TOO_BROAD_THRESHOLD:
        return _too_broad(total, "client scripts", "Pass a table name to filter.")

    return {
        "table_filter": table_name or "(any)",
        "total_matches": total,
        "returned": len(records),
        "complete": total <= len(records),
        "client_scripts": [
            {"name": c.get("name"), "table": c.get("table"),
             "type": c.get("type"), "sys_id": c.get("sys_id")}
            for c in records
        ],
    }


def list_ui_policies(table_name: str = "") -> dict:
    """UI policies for a table."""
    query = f"table={table_name}" if table_name else ""
    records, total, error = _query(
        "sys_ui_policy", query,
        fields=["short_description", "table", "active", "sys_id"],
    )
    if error:
        return error
    if total > TOO_BROAD_THRESHOLD:
        return _too_broad(total, "UI policies", "Pass a table name to filter.")

    return {
        "table_filter": table_name or "(any)",
        "total_matches": total,
        "returned": len(records),
        "complete": total <= len(records),
        "ui_policies": [
            {"description": p.get("short_description"), "table": p.get("table"),
             "sys_id": p.get("sys_id")}
            for p in records
        ],
    }


def list_ui_actions(table_name: str = "") -> dict:
    """UI actions for a table."""
    query = f"table={table_name}" if table_name else ""
    records, total, error = _query(
        "sys_ui_action", query,
        fields=["name", "table", "active", "client", "sys_id"],
    )
    if error:
        return error
    if total > TOO_BROAD_THRESHOLD:
        return _too_broad(total, "UI actions", "Pass a table name to filter.")

    return {
        "table_filter": table_name or "(any)",
        "total_matches": total,
        "returned": len(records),
        "complete": total <= len(records),
        "ui_actions": [
            {"name": a.get("name"), "table": a.get("table"),
             "client_side": a.get("client"), "sys_id": a.get("sys_id")}
            for a in records
        ],
    }


def list_flow_designer_flows(name_contains: str = "") -> dict:
    """Flow Designer flows."""
    query = f"nameLIKE{name_contains}" if name_contains else ""
    records, total, error = _query(
        "sys_hub_flow", query, fields=["name", "active", "sys_id"]
    )
    if error:
        return error
    if total > TOO_BROAD_THRESHOLD:
        return _too_broad(total, "flows", "Pass a name substring to filter.")

    return {
        "filter": name_contains or "(all)",
        "total_matches": total,
        "returned": len(records),
        "complete": total <= len(records),
        "flows": [
            {"name": f.get("name"), "active": f.get("active"), "sys_id": f.get("sys_id")}
            for f in records
        ],
    }


def list_legacy_workflows(table_name: str = "") -> dict:
    """Legacy graphical workflows."""
    query = f"table={table_name}" if table_name else ""
    records, total, error = _query(
        "wf_workflow", query, fields=["name", "table", "active", "sys_id"]
    )
    if error:
        return error
    if total > TOO_BROAD_THRESHOLD:
        return _too_broad(total, "workflows", "Pass a table name to filter.")

    return {
        "table_filter": table_name or "(any)",
        "total_matches": total,
        "returned": len(records),
        "complete": total <= len(records),
        "workflows": [
            {"name": w.get("name"), "table": w.get("table"), "sys_id": w.get("sys_id")}
            for w in records
        ],
    }


def list_scheduled_jobs(name_contains: str = "") -> dict:
    """Scheduled script executions."""
    query = f"nameLIKE{name_contains}" if name_contains else ""
    records, total, error = _query(
        "sysauto_script", query, fields=["name", "active", "run_type", "sys_id"]
    )
    if error:
        return error
    if total > TOO_BROAD_THRESHOLD:
        return _too_broad(total, "scheduled jobs", "Pass a name substring to filter.")

    return {
        "filter": name_contains or "(all)",
        "total_matches": total,
        "returned": len(records),
        "complete": total <= len(records),
        "jobs": [
            {"name": j.get("name"), "active": j.get("active"), "sys_id": j.get("sys_id")}
            for j in records
        ],
    }


def list_email_notifications(table_name: str = "") -> dict:
    """Email notifications."""
    query = f"collection={table_name}" if table_name else ""
    records, total, error = _query(
        "sysevent_email_action", query,
        fields=["name", "collection", "active", "event_name", "sys_id"],
    )
    if error:
        return error
    if total > TOO_BROAD_THRESHOLD:
        return _too_broad(total, "notifications", "Pass a table name to filter.")

    return {
        "table_filter": table_name or "(any)",
        "total_matches": total,
        "returned": len(records),
        "complete": total <= len(records),
        "notifications": [
            {"name": n.get("name"), "table": n.get("collection"),
             "event": n.get("event_name"), "sys_id": n.get("sys_id")}
            for n in records
        ],
    }


def list_access_controls(table_name: str = "", operation: str = "") -> dict:
    """ACLs for a table and/or operation."""
    clauses = []
    if table_name:
        clauses.append(f"nameSTARTSWITH{table_name}")
    if operation:
        clauses.append(f"operation={operation}")
    query = "^".join(clauses)

    records, total, error = _query(
        "sys_security_acl", query,
        fields=["name", "operation", "active", "admin_overrides", "condition",
                "script", "sys_id"],
    )
    if error:
        return error
    if total > TOO_BROAD_THRESHOLD:
        return _too_broad(total, "ACLs",
                          "Pass a table name and/or operation (read/write/create/delete).")

    return {
        "table_filter": table_name or "(any)",
        "operation_filter": operation or "(any)",
        "total_matches": total,
        "returned": len(records),
        "complete": total <= len(records),
        "acls": [
            {
                "name": a.get("name"),
                "operation": a.get("operation"),
                "active": a.get("active"),
                "admin_overrides": a.get("admin_overrides"),
                "has_condition": bool(a.get("condition")),
                "has_script": bool(a.get("script")),
            }
            for a in records
        ],
    }


def list_roles(name_contains: str = "") -> dict:
    """Roles."""
    query = f"nameLIKE{name_contains}" if name_contains else ""
    records, total, error = _query(
        "sys_user_role", query,
        fields=["name", "description", "elevated_privilege", "sys_id"],
    )
    if error:
        return error
    if total > TOO_BROAD_THRESHOLD:
        return _too_broad(total, "roles", "Pass a name substring to filter.")

    return {
        "filter": name_contains or "(all)",
        "total_matches": total,
        "returned": len(records),
        "complete": total <= len(records),
        "roles": [
            {"name": r.get("name"), "elevated": r.get("elevated_privilege")}
            for r in records
        ],
    }


def count_records(table_name: str, filter_query: str = "") -> dict:
    """Count records in a table via X-Total-Count header. Does not download rows."""
    config_error = _check_config()
    if config_error:
        return config_error

    params = {"sysparm_limit": 1}
    if filter_query:
        params["sysparm_query"] = filter_query

    try:
        resp = _get(table_name, params=params)
    except requests.HTTPError as e:
        return {"error": f"{e} (table: {table_name})"}
    except requests.RequestException as e:
        return {"error": f"Request failed: {e}"}

    return {
        "table": table_name,
        "filter": filter_query or "(none)",
        "count": resp.headers.get("X-Total-Count", "unknown"),
    }


def get_sample_records(table_name: str, filter_query: str = "", limit: int = 3) -> dict:
    """A few actual records, to inspect real field values."""
    try:
        limit = min(int(limit), 5)
    except (TypeError, ValueError):
        limit = 3

    records, total, error = _query(table_name, filter_query, limit=limit)
    if error:
        return error

    return {
        "table": table_name,
        "filter": filter_query or "(none)",
        "total_in_table": total,
        "returned": len(records),
        "records": records,
    }


# ---------------------------------------------------------------------------
# Tool registry — name -> (function, description)
# Used by server.py for routing and for building prompts.
# ---------------------------------------------------------------------------

TOOL_REGISTRY = {
    # --- Table structure ---
    "get_table_metadata": (
        get_table_metadata,
        "Arg: table name. Returns that table's definition — label, which table it "
        "extends, its scope, its package sys_id. Use to identify what a table is and "
        "which product owns it. Does NOT return records or columns."
    ),
    "list_child_tables": (
        list_child_tables,
        "Arg: table name. Returns every table that inherits from it. Use for 'what "
        "types of X exist' — pass 'task' to get incident/problem/change, or "
        "'cmdb_ci' to get all CI classes."
    ),
    "list_table_columns": (
        list_table_columns,
        "Arg: table name. Returns that table's columns — column name, label, data "
        "type, and which table a reference column points to. Use to confirm exact "
        "field names before writing code."
    ),
    "list_tables_referencing_table": (
        list_tables_referencing_table,
        "Arg: table name. Returns every OTHER table with a reference column pointing "
        "at it. Use to find what depends on a table — pass 'sys_user' to find every "
        "table with a user field."
    ),

    # --- Products, packages, scopes ---
    "list_installed_packages": (
        list_installed_packages,
        "Optional arg: name substring (omit for all). Returns installed "
        "products/applications with their sys_id, which list_tables_in_package "
        "needs. NOTE: frequently ACL-blocked — if it errors, use "
        "list_tables_by_name_prefix instead."
    ),
    "list_application_scopes": (
        list_application_scopes,
        "Optional arg: name substring (omit for all). Returns application scopes "
        "(an app's namespace, e.g. 'x_acme_app'). Most out-of-box ITSM tables sit in "
        "'global', so scope alone cannot separate one ITSM product from another."
    ),
    "list_tables_in_package": (
        list_tables_in_package,
        "Arg: package sys_id (get it from list_installed_packages). Returns every "
        "table that package owns. Primary tool for 'which tables belong to product X'."
    ),
    "list_tables_in_scope": (
        list_tables_in_scope,
        "Arg: scope name, e.g. 'global' or 'x_acme_app'. Returns every table in that "
        "scope. Warning: 'global' contains thousands of tables."
    ),
    "list_tables_by_name_prefix": (
        list_tables_by_name_prefix,
        "Arg: table-name prefix. Returns every table whose name starts with it — "
        "'sn_risk' for Risk Management, 'sn_compliance' for Compliance, 'cmdb_ci' "
        "for CIs. Best way to enumerate a product's tables when "
        "list_installed_packages is ACL-blocked."
    ),

    # --- Server-side code ---
    "list_business_rules": (
        list_business_rules,
        "Optional args: table name, then name substring (omit both for all). Returns "
        "each rule's name, table, when it runs, order, active flag, sys_id — NOT the "
        "script body. Use get_business_rule_code for the code."
    ),
    "get_business_rule_code": (
        get_business_rule_code,
        "Arg: business rule sys_id (get it from list_business_rules). Returns that "
        "rule's full detail including its complete script body and condition."
    ),
    "search_script_bodies": (
        search_script_bodies,
        "Args: search text, then object type — business_rule, script_include, "
        "client_script, or ui_action (defaults to business_rule). Searches INSIDE "
        "script code. Use to find existing code patterns, e.g. 'setAbortAction'."
    ),
    "list_script_includes": (
        list_script_includes,
        "Optional arg: name substring (omit for all). Returns reusable server-side "
        "classes — name, API name, sys_id — NOT the code. Use "
        "get_script_include_code for the code."
    ),
    "get_script_include_code": (
        get_script_include_code,
        "Arg: script include sys_id (get it from list_script_includes). Returns its "
        "full detail including its complete script body."
    ),

    # --- Client-side code ---
    "list_client_scripts": (
        list_client_scripts,
        "Optional arg: table name (omit for all). Returns browser-side form scripts "
        "— name, table, type (onLoad/onChange/onSubmit), sys_id."
    ),
    "list_ui_policies": (
        list_ui_policies,
        "Optional arg: table name (omit for all). Returns UI policies — declarative "
        "rules making fields mandatory, read-only, or hidden without code."
    ),
    "list_ui_actions": (
        list_ui_actions,
        "Optional arg: table name (omit for all). Returns form buttons, list "
        "buttons, and context menu links, and whether each runs client- or "
        "server-side."
    ),

    # --- Automation ---
    "list_flow_designer_flows": (
        list_flow_designer_flows,
        "Optional arg: name substring (omit for all). Returns Flow Designer flows — "
        "the current automation engine."
    ),
    "list_legacy_workflows": (
        list_legacy_workflows,
        "Optional arg: table name (omit for all). Returns legacy graphical workflows "
        "— the older automation engine being phased out in favor of Flow Designer."
    ),
    "list_scheduled_jobs": (
        list_scheduled_jobs,
        "Optional arg: name substring (omit for all). Returns scripts that run on a "
        "timer rather than being triggered by a record change."
    ),
    "list_email_notifications": (
        list_email_notifications,
        "Optional arg: table name (omit for all). Returns email/SMS notifications "
        "and the events that trigger them."
    ),

    # --- Security ---
    "list_access_controls": (
        list_access_controls,
        "Optional args: table name, then operation (read, write, create, or delete). "
        "Omit both for all. Returns ACLs, and flags whether each has a condition or "
        "script. Use to explain why access to something is denied."
    ),
    "list_roles": (
        list_roles,
        "Optional arg: name substring (omit for all). Returns roles — name, "
        "description, and whether the role carries elevated privilege."
    ),

    # --- Records ---
    "count_records": (
        count_records,
        "Args: table name, then optional encoded filter such as 'active=true' or "
        "'state=1'. Returns only the record count, does not download rows."
    ),
    "get_sample_records": (
        get_sample_records,
        "Args: table name, then optional encoded filter, then optional row count "
        "(max 10, default 3). Returns full record rows to inspect real field values. "
        "Use sparingly — output is large."
    ),
}

if __name__ == "__main__":
    import sys
    import json

    if len(sys.argv) < 2:
        print("Available tools:")
        for name, (_, desc) in TOOL_REGISTRY.items():
            print(f"  {name:28} {desc}")
        print("\nUsage: python3 servicenow.py <tool_name> [args...]")
        sys.exit(0)

    tool_name = sys.argv[1]
    if tool_name not in TOOL_REGISTRY:
        print(f"Unknown tool: {tool_name}")
        sys.exit(1)

    func = TOOL_REGISTRY[tool_name][0]
    args = sys.argv[2:]
    print(json.dumps(func(*args), indent=2))
