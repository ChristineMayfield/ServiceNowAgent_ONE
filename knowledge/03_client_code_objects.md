# Client-Side Code Objects

- **Client Script (sys_script_client)** — runs in browser. Types: onLoad, onChange, onSubmit, onCellEdit (lists).
- **UI Policy (sys_ui_policy)** — declarative field behavior (mandatory/read-only/visible) based on conditions, no code needed for simple cases.
- **UI Action (client-side)** — button executes client script (e.g. confirm dialog) before/instead of server call.
- **Catalog Client Script** — same as Client Script but scoped to Service Catalog item forms.

Reference: https://developer.servicenow.com/dev.do — Reference > API Reference (Client)
