# Server-Side JS APIs

- **GlideRecord** — query/insert/update/delete records. Core object for almost all server scripts.
- **GlideAggregate** — like GlideRecord but for COUNT/SUM/AVG/MIN/MAX instead of row data.
- **GlideSystem (`gs`)** — utility methods: logging (`gs.info`), user info, messages, date/time helpers.
- **GlideAjax** — lets client scripts call a Script Include on the server without a full page load.
- **GlideDateTime / GlideDate** — date/time handling with timezone awareness.
- **ScopedGlideElement** — wraps field values in scoped apps; behaves like GlideElement with scope restrictions.
- **GlideSecurityManager** — check current user's table/field-level access per ACLs.

Reference: https://developer.servicenow.com/dev.do#!/reference/api/latest/server
