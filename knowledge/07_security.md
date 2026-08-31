# Security

- **ACL (sys_security_acl)** — controls read/write/create/delete per table or field. Evaluated by: role match AND condition AND script (all must pass).
- **Role (sys_user_role)** — named permission grouped to users/groups; ACLs reference roles as one gating condition.
- **Data Policy** — server-side mandatory/read-only enforcement, mirrors UI Policy but applies to API writes too (not just UI).
- **ACL evaluation order matters** — most specific (field-level) checked before table-level; a denial at any required layer blocks access.

Reference: https://docs.servicenow.com — search "access control rules ACL"
