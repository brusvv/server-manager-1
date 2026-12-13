# CLI, TUI and Action Dispatch Architecture

> Status: TARGET / DECISION for `fix/beta-1-install-update-safety`.
> Code baseline: `f4d04fe7aaf150e2fe61b3ac8387b264d795cb5f`.
> Additive to `docs/ARCHITECTURE.md`; implementation must be incremental.

## 1. Core decision

Interactive menus, non-interactive CLI commands, and internal workflow calls are three entry adapters over the same stable action layer. They must never implement separate copies of an operation.

- TUI renders state, collects input, navigates, confirms plans, renders results.
- CLI parses commands/flags, validates non-interactive input, writes result data to stdout and diagnostics to stderr.
- Internal callers invoke the same application action without menu/CLI parsing or terminal requirements.
- Actions/workflows own policy, inspection, planning, validation, execution, verification and result semantics.
- Adapters own systemd, Docker, filesystem, network, SSH and external API I/O.

Keep interactive domain menus next to their domain. Do not create a separate `lib/ui/` menu tree. Keep `lib/cli/` as the non-interactive command surface. The current `lib/panel/cli.sh` is an interactive input collector for installation, not the top-level CLI router.

## 2. Target call graph

```text
server-manager.sh
  └─ cli_run(argv)
       ├─ no command + TTY -> TUI application
       │    └─ domain menu renderer/controller
       │         └─ action_dispatch(action_id, input)
       ├─ command present -> CLI parser/router
       │    └─ action_dispatch(action_id, input)
       └─ no TTY + no command -> usage/error; never prompt or hang

internal module
  └─ action_dispatch(action_id, input)
       └─ workflow: inspect -> validate -> plan -> approve -> revalidate
                    -> journal -> apply -> verify -> structured result
```

The action dispatcher is the stable seam. UI functions do not call installer internals directly; CLI routes do not implement shell commands independently.

## 3. Action Registry

Every user-visible operation has a stable, unique ID independent of menu number, display label, module path and CLI spelling. Illustrative IDs:

- `panel.inspect`, `panel.install`, `panel.update`, `panel.restart`
- `panel.backup.create`, `panel.backup.list`, `panel.reinstall`
- `telemt.inspect`, `telemt.install`, `telemt.user.list`, `telemt.user.add`, `telemt.user.delete`
- `hy2.inspect`, `hy2.install`, `hy2.user.add`, `hy2.user.delete`
- `migration.panel`, `migration.telemt`, `migration.hy2`, `migration.all`
- `system.inspect`, `system.dependencies.inspect`, `manager.update`

Registry metadata defines: action ID, domain, operation, description, input schema, execution class (read-only/mutating/destructive/long-running), privilege and preconditions, TTY requirement (default false for the action), idempotency/retry policy, ownership/adoption requirement, confirmation policy, result schema, stable errors and supported entry adapters.

Do not store executable shell snippets or eval-able expressions in the registry. Use an allow-listed mapping from action ID to a function. Never derive function names from unchecked input.

## 4. Menu definition and navigation

Domain menus stay domain-owned: `lib/panel/menu.sh`, `lib/telemt/menu.sh`, `lib/hy2/menu.sh`. The top-level menu stays cross-domain.

A menu entry is either a navigation node (opens another menu) or an action node (dispatches one stable action ID). Menu definitions contain no operation logic. Numeric positions are presentation only and are not a script/automation API.

The menu controller owns navigation: `0` returns to the parent menu, `q` exits; returning from an action returns to the invoking menu; domain actions never call `exit`; no blanket `|| true`; pause-after-action is a TUI policy; TTY input is isolated behind an input provider; EOF/Ctrl+C have explicit handling; progress is rendered from operation events; status is refreshed after operations.

Keep the shared menu framework small. It renders rows, reads a choice and invokes navigation/action callbacks. It is not a generic plugin framework or arbitrary menu DSL.

## 5. CLI contract

Intended grammar:

```bash
server-manager                         # TUI, only when stdin/stdout are TTY
server-manager panel status
server-manager panel install --mode colocated
server-manager panel update
server-manager telemt user list --json
server-manager telemt user add --name alice
server-manager hy2 user delete --name alice
server-manager migration all --target 203.0.113.10
server-manager system inspect --json
```

Rules:
1. No command + interactive TTY opens TUI.
2. No command + non-TTY prints usage to stderr and exits non-zero; never prompts.
3. Missing required input is a usage/validation error. Never silently opens TUI or prompts unless interactive mode is explicitly requested and a TTY exists.
4. `--json` emits exactly one documented JSON result on stdout; no banners, spinners or progress on stdout.
5. Human results may use stdout; diagnostics/progress/warnings use stderr.
6. Exit code 0 means success. Non-zero codes are stable by error class where practical.
7. `--yes` satisfies only explicitly satisfiable confirmation gates; it never bypasses validation, ownership, revalidation or destructive safeguards.
8. Avoid secrets in argv; use protected stdin/file/TTY inputs and never echo secrets.
9. Help/completion derive from the same command metadata.
10. CLI spellings are a compatibility contract; menu numbers and labels are not.

## 6. Input providers

Separate parameter acquisition from operation execution. TTY provider prompts and masks secrets; args provider parses flags; JSON provider handles structured stdin/file input; defaults provider supplies safe documented non-secret defaults. All produce the same validated input object.

Domain workflows do not call `read`, inspect `/dev/tty`, prompt, or depend on TTY. The current panel install collectors use Bash dynamic scoping; preserve and characterize their behaviour first, then replace the hidden output contract with explicit inputs in a separate step. Do not combine this with dispatcher introduction.

## 7. Results, errors and progress

Result contract: `ok`, `action_id`, optional UUID `operation_id`, `status` (completed/failed/cancelled/partial/recovery_required), action-specific `data`, stable `error` code/message/remediation, structured `warnings`, optional progress `events`.

Do not require all internal calls to serialize JSON. Internal functions pass validated data through a typed wrapper; CLI JSON is an output adapter. Avoid global mutable result variables as a permanent API.

Progress goes to stderr in human mode and to a documented event stream only when explicitly requested. It must not be interleaved into JSON stdout.

Reusable actions return status and structured errors. The process entrypoint maps them to exit codes; reusable actions do not call fatal `exit` helpers. This is essential for nested callers and command substitution.

## 8. State display and inspection

The main screen uses a read-only status snapshot from inspectors, not ad-hoc tests in menu rendering. Each component reports installed/not_installed/partial/unknown, running/stopped/degraded/unknown, known version, detected provider/runtime mode, actionable warning and last operation outcome.

Observed resources are not automatically owned by Server Manager. A detected service/container/path may be displayed, but destructive actions require durable ownership evidence or explicit adoption. Never infer ownership from a matching name alone.

Inspection must have bounded timeouts and predictable latency. Use caching only when justified; report stale/unknown data rather than blocking the UI indefinitely. Prefer one consistent inspection snapshot over a subprocess for every field.

## 9. Installation and update wizard

Install, update, migration, reinstall and removal use one flow:

```text
Inspect -> Collect input -> Validate -> Build plan -> Show summary
        -> Confirm -> Revalidate -> Journal -> Apply -> Verify -> Result
```

A plan states current and desired state; exact components/resources created, changed, restarted or removed; affected ports, paths, units, containers and API objects; backup/rollback availability and limitations; downtime/connectivity risks; unresolved ownership conflicts.

Keep CREATE, UPDATE, RECONCILE, REPAIR, REINSTALL and REMOVE distinct. Fail closed when safe preconditions cannot be established.

## 10. Verified branch findings and consequences

Verified at branch HEAD `f4d04fe7aaf150e2fe61b3ac8387b264d795cb5f`: `server-manager.sh` loads `lib/cli/router.sh` and calls `cli_run "$@"`; router is transitional and dispatches only `migrate`, otherwise opens `main_menu`; main menu is in `lib/common/menu.sh`; domain menus are in `lib/panel/menu.sh`, `lib/telemt/menu.sh`, `lib/hy2/menu.sh`; `lib/panel/cli.sh` is an interactive installer input collector; menus directly invoke domain functions/external management scripts; many branches use `|| true` and embed Enter pauses; functions prompt through `/dev/tty`; main menu uses bespoke component checks rather than one typed snapshot.

`lib/ui/output.sh` currently writes UI/diagnostics to stderr. Some historical contract text still describes earlier stdout behaviour and requires reconciliation to this branch's source before implementation.

No complete Action Registry or shared menu controller exists yet.

## 11. Target file responsibilities

```text
lib/cli/
  router.sh       # argv -> action ID; no domain logic
  registry.sh     # allow-listed action metadata/handlers
  result.sh       # result/error contract and exit mapping
  input.sh        # args/stdin validation helpers
  exec.sh         # safe subprocess wrappers
lib/common/
  menu.sh         # top-level entry menu
  menu_runtime.sh # small navigation/render/choice primitives
lib/panel/menu.sh # Panel screens and action bindings
lib/telemt/menu.sh
lib/hy2/menu.sh
```

Do not create all files empty up front. Add each when a real consumer and tests exist. Do not rename `lib/panel/cli.sh` during this work.

## 12. Implementation sequence

1. Reconcile current/target claims in `ARCHITECTURE.md`, `CONTRACTS.md`, `ENGINEER.md`; no code change.
2. Add characterization tests for TTY/no-TTY, menu routing, error propagation, stdout/stderr and the current install-input sequence.
3. Define action/result/error contracts and allow-listed dispatcher; initially wrap existing functions and preserve parameters/call order.
4. Implement read-only CLI commands first (`system.inspect`, component status), then a low-risk mutation.
5. Add the small menu runtime and migrate one domain at a time.
6. Replace inline Enter prompts and `|| true` with common result handling.
7. Extract input providers from domain operations, keeping current interactive behaviour.
8. Add TUI/CLI contract tests, PTY tests, mocked subprocess tests and tests for dangerous-action gates.
9. Deprecate legacy entrypoints only after all callers have migrated.

Each stage keeps the existing TUI usable and must not mutate production. No bulk menu rewrite and no combination with provider, firewall or topology changes.

## 13. Testing requirements

- Bash syntax and source/load order.
- TTY/non-TTY invocation, EOF and Ctrl+C handling.
- TUI selection/navigation/back/quit and return-to-caller behaviour.
- Same action ID produces equivalent operation result via TUI, CLI and internal caller.
- Clean JSON stdout, stderr diagnostics and correct exit propagation.
- Required/optional args, invalid enum/range, missing dependency.
- No implicit prompt; `--yes` cannot bypass hard safety gates.
- Destructive actions require plan, approval and ownership proof.
- Menu references resolve to registered action/menu IDs; registry IDs and CLI names are unique.
- Timeout, cancellation, partial and recovery-required results.

## 14. Non-goals

- Replacing Bash with a full-screen TUI framework.
- Splitting all domain menus into a separate UI directory.
- A generic plugin marketplace or arbitrary executable menu definitions.
- Changing install/runtime semantics while introducing the dispatcher.
- Making menu numbers a public API.
- Allowing `--yes` to bypass hard safety constraints.
