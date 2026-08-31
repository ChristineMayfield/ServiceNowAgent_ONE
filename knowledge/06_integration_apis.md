# Integration APIs

- **Table API (REST)** — generic CRUD over any table via `/api/now/table/<table>`. What this agent uses today.
- **Scripted REST API (sys_ws_definition)** — custom REST endpoints with custom logic, built by admin/dev.
- **Import Sets + Transform Maps** — bulk load external data into staging table, map fields into target table.
- **SOAP Web Services** — legacy integration method, largely replaced by REST.
- **Attachment API** — upload/download file attachments via REST.

Reference: https://developer.servicenow.com/dev.do#!/reference/api/latest/rest
