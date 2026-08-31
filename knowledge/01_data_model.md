# Data Model

- **task** — base table for incident, problem, change, request. Shared fields: state, priority, assigned_to.
- **cmdb_ci** — base Configuration Item table. Extended by class-specific CI tables (server, application, etc).
- **Table extension** — child tables inherit parent fields (e.g. incident extends task). Query parent table to see all children's records.
- **Reference fields** — point to a sys_id in another table. Dot-walking: `field.other_field` reads related table's field without a separate query.
- **sys_dictionary** — defines every field: type, table, label, mandatory, max length.
- **sys_db_object** — defines every table: name, label, scope, package, extends.
- **Choice lists** — sys_choice table stores dropdown values per field.
- **Domain separation** — sys_domain field restricts record visibility by company/business unit (if enabled).

Reference: https://docs.servicenow.com — search "table architecture" and "CMDB data model"
