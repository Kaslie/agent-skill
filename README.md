# Native tool execution

Use the agent's existing tools. There is nothing to install or run. No required skill, model provider, background service or persistent execution state.

## Use

Keep one reviewed copy of [instructions.md](instructions.md) per user, outside any checkout. From this repository, after reviewing changes:

```sh
mkdir -p "$HOME/.agents"
install -m 600 instructions.md "$HOME/.agents/instructions.md"
```

This updates the shared policy. A pull alone never changes active instructions. Connect each harness once; there is **no universal filename** all agents read.

| Client | Connect to the shared file |
| --- | --- |
| Oh My Pi | Add a line containing `@` followed by the absolute file path to `~/.omp/agent/APPEND_SYSTEM.md`. |
| Mistral Vibe | Link `~/.vibe/AGENTS.md` to the shared file if the destination is unused. |
| OpenCode | Link `~/.config/opencode/AGENTS.md` to the shared file if unused, or include its path in the existing `instructions` list. |
| Other clients | Use the client's global include mechanism, or merge the text once if imports aren't supported. |

For example, `ln -s "$HOME/.agents/instructions.md" "$HOME/.vibe/AGENTS.md"` works when the parent exists and the destination is unused. Never replace personal rules with a link. Keep provider settings, tool permissions and project-specific rules separate. Remove older copies of the same guidance, then start fresh sessions. If a harness doesn't follow links, use a supported include or merge the text manually.

The policy is guidance, not an execution hook or a permission grant. Read-only roles can batch allowed calls. In unattended sessions where shell approval is unavailable, prefer native reads. A generated script should replace predictable round trips, not add setup or verification calls to a simple lookup.

For example, if a manifest lists active services and each has a different config, ask which services exceed the declared default. The agent can generate a single scoped read, derive the paths, apply the default, check coverage, and return the exceptions. It need not make a model request per service. Missing inputs are not successful checks. A choice about what a setting means still belongs to the agent or user.

## Optional skill

[local-audit](skills/local-audit/SKILL.md) collects strict JSON/TOML checking pitfalls. If useful, copy its directory into `~/.agents/skills/` or your harness's native skill location. It has no scripts or dependencies. Discovery is not an execution hook. No other tasks need to use it.

## Migrating from the standalone version

Remove the old helper-routing paragraphs from client and role instructions. Replace the old `local-audit` descriptor and retire `local-evidence` and `local-impact` if installed. Check for other callers first. With old jobs stopped, move the old `~/.local/bin/agent-skill`, `~/.local/bin/agent-evidence`, `~/.local/share/agent-skills` and `~/.local/state/agent-skills` to a private backup outside the search paths. Keep any historical database private. There is no registry to migrate.
