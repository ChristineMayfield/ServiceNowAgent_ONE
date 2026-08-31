# Server-Side Code Objects

- **Business Rule (sys_script)** — runs on insert/update/delete/query. Types: before (can alter/abort), after (side effects), async (background), display (loads data to client).
- **Script Include (sys_script_include)** — reusable server-side class. Called from Business Rules, other Script Includes, GlideAjax.
- **UI Action (server-side)** — button/link logic; can run server script on click.
- **Scheduled Job (sysauto_script)** — runs script on a schedule, no user trigger.
- **Fix Script (sys_script_fix)** — one-time manual script, run by admin, not triggered by events.
- **Workflow (wf_workflow)** — legacy graphical automation; largely superseded by Flow Designer.

Reference: https://developer.servicenow.com/dev.do — Reference > API Reference (Server)
