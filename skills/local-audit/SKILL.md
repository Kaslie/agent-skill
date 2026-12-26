---
name: local-audit
description: Pitfalls when explicitly checking strict JSON or TOML syntax across files, especially duplicate keys and non-standard numbers. Not needed for ordinary reads.
---

Use the project's parser or a suitable native tool. Adapt the check to the requested format and scope; no particular command is required.

- Syntax is not schema validation. Confirm whether a strict dialect is intended. Some JSON parsers silently discard duplicate keys or accept NaN and Infinity. For strict JSON, reject those extensions at every nesting level. With Python's `json`, this requires `object_pairs_hook` and `parse_constant`. For TOML, use a TOML parser, not a JSON conversion.
- Only check authorized inputs. For paths discovered from other files, verify scope and avoid following links outside it. Never execute configuration content or print secrets.
- Verify coverage: distinguish valid, malformed, inaccessible and unexamined files. An empty match set is not a successful validation. Return paths and concise diagnostics with line numbers where available. Recheck only changed or unresolved files.
