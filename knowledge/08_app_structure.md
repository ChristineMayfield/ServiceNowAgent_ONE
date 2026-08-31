# Application Structure

- **Scoped Application (sys_scope)** — isolates an app's tables/code from global namespace; own scope prefix (e.g. `x_acme_app`).
- **Update Set (sys_update_set)** — packages configuration changes for migration between instances (dev → test → prod).
- **Package/Plugin (sys_package)** — an installable ServiceNow product/application; tables and code objects reference which package owns them via sys_db_object.sys_package.
- **Global scope** — default, unscoped namespace; most out-of-box ITSM/CSM/etc tables live here even though they're logically separate products.

Reference: https://docs.servicenow.com — search "scoped applications overview"
