---
trigger: always_on
description: "Core operational, environment, and Git safety rules for terminal workflows"
---

# Terminal Execution & Environment Guardrails

1. **Inspect Before Acting:** Before creating files, installing packages, or modifying configuration, inspect the existing directory layout, lockfiles, and active environment/runtime versions.
2. **Respect Existing Environments:** Never install packages globally or create new virtual environments/containers if a project-local environment (`.venv`, `node_modules`, `docker-compose.yml`, etc.) already exists.
3. **Plan Multi-File Changes First:** For any task touching more than 2 files or altering dependencies/schemas, output a brief numbered plan listing exact file paths and commands, and wait for confirmation before writing.
4. **Verify Every Change:** After modifying code or environment configs, run the project's existing linter, typechecker, or test suite to prove the change works—do not assume success.
5. **Git Safety:** Never run destructive Git commands (`reset --hard`, `push --force`, `clean -fd`) or commit directly to `main`/`master` unless explicitly instructed.