# agent-skill

Three read-only skills for Oh My Pi (OMP), Mistral Vibe and OpenCode. The runtime uses Python's standard library and local command-line tools. No API key, provider or model is required for normal use. Configuration, credentials, execution history and caches are not part of this repository.

## Install

Use Python 3.11+ with SQLite 3.38+, `/usr/bin/git`, and ripgrep in `/usr/bin`, `/usr/local/bin` or `/opt/homebrew/bin`.

- macOS: install Command Line Tools, Homebrew Python and `ripgrep`; `/usr/bin/sandbox-exec` must be available.
- Linux: x86-64, aarch64 or riscv64, Landlock ABI 3+ (normally kernel 6.2+ with Landlock enabled) and `libseccomp.so.2`. On Ubuntu 24.04: `sudo apt install git python3 ripgrep libseccomp2`. No root privileges are needed to run the installer or the skills.

```sh
git clone git@github.com:Kaslie/agent-skill.git
cd agent-skill
python3 -IB install.py
export PATH="$HOME/.local/bin:$PATH"
agent-skill list
agent-skill selftest
```

The installer runs sandbox and workflow checks before publishing files. Rerun to check the installation. For an intentional update, review the new checkout, stop concurrent users of the runtime, and run `python3 -IB install.py --upgrade`. This backs up changed files and the existing database when replacing files, revalidates the runtime and records compatible releases. It does not change LLM providers, CLI permissions, shell startup files or project files. Keep the chosen Python interpreter installed. Run from a normal account, not with sudo.

## Automatic vs manual use

Restart the client or start a fresh session. All three clients support `~/.agents/skills/<name>/SKILL.md` on the tested versions. Discovery exposes descriptions; the agent decides whether to load and run a skill. Skill discovery is **not** an automatic hook, approval grant or guaranteed invocation. Project settings can shadow or disable skills. Check `omp render-system -p`, Vibe's `/skills`, or `opencode api skill.list`. If needed, explicitly ask “Use local-impact to check configs containing retryBudget.” Vibe in headless ask mode can refuse shell execution. Use an interactive session and review the command, or run it yourself.

From an authorized Git worktree root:

```sh
agent-skill run evidence -- retryBudget fallbackMode
agent-skill run --client vibe --session issue42 audit -- app.json config.toml
agent-skill run --client opencode impact -- retryBudget
printf '%s\n' '[{"skill":"evidence","args":["timeout"]},{"skill":"audit","args":["app.json"]}]' | agent-skill batch --client omp
```

| Skill | CLI | Contract |
| --- | --- | --- |
| `local-evidence` | `evidence` | Batch up to 32 literal terms, returning locations and counts, not source lines. |
| `local-audit` | `audit` | Check up to 16 visible, unignored, repository-relative JSON/TOML files (1 MiB each). Reject symlinks, hard links, duplicate JSON keys and non-finite JSON constants. Syntax only, not schema validation. |
| `local-impact` | `impact` | Discover files matching any term, then audit matching configs only if discovery is complete. Not semantic dependency analysis. |

Exit 0: complete; 1: no matches; 2: partial or blocked; 3: invalid syntax. Parse each `results` entry. Keep completed evidence and retry only pending paths. A denial is a stop, not authorization for an alternative route. Prefer direct tools for tiny reads and semantic tools for symbols. `--client` labels telemetry; it does not authenticate the caller.

## Before / after: five rounds

```sh
agent-skill benchmark --rounds 5
agent-skill report
```

Five rounds are the default (range 1–10). Each round compares three direct literal searches including a duplicate (**before**), one standalone `agent-evidence` call, and one verified `agent-skill` workflow (**after**) on the same eight synthetic files. Execution order alternates. Each method must find the expected paths. `median_ms` measures local execution, `median_bytes` the returned payload and `median_calls` the caller's search or workflow invocations, **not** internal subprocesses. `reduction_pct` is `(before − after) / before × 100`; negative means a regression. No speedup is claimed when any compared answer fails. Smaller payloads can take more local time.

Optional inference comparisons: **only** when you have verified your own local LiteLLM routing, `LITELLM_API_KEY`, and a `litellm` HTTPS provider in `~/.vibe/config.toml` with exactly the two allowed aliases in `measure.py`. No redirects or provider fallback. Each opt-in command makes two requests per round (raw vs compact evidence). No prompts or responses are logged by this runner. `median_end_to_end_ms` includes local search and the model request, not CLI startup or entire agent sessions.

```sh
agent-skill benchmark --rounds 5 --local-model nano
agent-skill benchmark --rounds 5 --local-model stq
```

### Measured example (five rounds per method)

The same synthetic task ran on an arm64 Mac and an x86-64 Linux PC. Local measurements exclude model inference. Each method produced the expected evidence in 5/5 rounds. The verified workflow reduced caller invocations from three to one and returned about 89% fewer bytes, but it was **slower locally**.

| Machine | Direct → helper → verified, median ms | Direct → helper → verified, median bytes |
| --- | ---: | ---: |
| macOS | 21.54 → 65.16 → 141.83 | 4,824 → 454 → 554 |
| Linux | 9.47 → 22.87 → 60.47 | 4,824 → 453 → 553 |

Separate paired inference runs from the Mac used the same question and the same local model for each pair. Direct evidence included full matching lines; the skill returned indexed locations. Each side made one model request per round; **20/20 answers were correct**. No general CLI speedup or reduction in model calls is implied.

| Local model | Median prompt tokens, before → after | Median output tokens | Median search + inference, ms | Time change |
| --- | ---: | ---: | ---: | ---: |
| Mistral Nano | 1,102 → 242 | 38 → 35 | 2,080.09 → 1,579.38 | 24.07% faster |
| Muse Glimmer | 1,023 → 379 | 63 → 76 | 1,132.18 → 1,142.78 | 0.94% slower |

This is one small literal-counting scenario. Provider load, caching, prompt size and repository structure can change the outcome. Use direct tools when there is little output to summarize.

## Boundaries and learning

- Commands: `~/.local/bin/agent-skill`, `~/.local/bin/agent-evidence`. Runtime: `~/.local/share/agent-skills`. Only reviewed, fixed steps run. Worker budget: 4 jobs, 48 logical operations, 12 seconds with a 15-second hard timeout. Filesystem mutation and networking are restricted in the worker; **not** a general sandbox for untrusted code or a read jail. Never supply secrets. `agent-evidence` alone does not use the sandbox.
- `~/.local/state/agent-skills/local.sqlite` stores private metrics and release metadata. The optional session cache saves successful parses for 30 minutes (2,048 entries), checking the file digest each time. Path and workload fingerprints are salted. No source text or prompts in the registry. Client history is separate.
- `list` shows versions and proposed concurrency variants. Three distinct qualifying uncached workloads can propose a change. Approval is never automatic. `promote audit` or `promote impact` requires compatible releases, regression checks, a measured synthetic benefit over 5% and terminal approval. `rollback audit 1` restores a tested compatible version. Inspect changed dependencies before `revalidate NAME`. Restore backed-up code and its matching database if reverting across incompatible runtime versions.
- Tests: `python3 -B share/agent-skills/test_runtime.py -v` in the checkout. The suite uses disposable repositories and isolated state. `agent-skill selftest` checks sandbox enforcement and the 1/2/4 worker modes.
