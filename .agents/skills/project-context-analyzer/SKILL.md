---
name: project-context-analyzer
description: >-
  Analyzes the whole project context at the beginning of a new chat by searching
  for and reading high-priority files such as project requirements, business
  rules, architecture docs, and governance constraints before reading or
  modifying any source code. Activate this skill ONLY on the first substantive
  turn of a new conversation before inspecting or editing code; do not re-run it
  on subsequent turns once project context has already been loaded.
---

# Project Context Analyzer

Build a complete mental model of the project's requirements, business rules, and operational constraints **before** reading or modifying any implementation code.

> **Run-Once Guardrail (New Chat Only):**
> Execute this workflow **only once at the beginning of a new chat** (the first turn where project context or code work is needed). If earlier turns in the current conversation already executed this skill or loaded the project's requirements and business rules, **skip this skill completely** and proceed directly with the user's request.

---

## Workflow

### 1. Check Session State
Before running any discovery commands, check the current conversation history:
- **Already initialized in this chat?** Stop immediately and continue with the task using the context already gathered.
- **Beginning of a new chat?** Proceed to Step 2 before reading or modifying source code files (`.cpp`, `.c`, `.h`, `.py`, `.ts`, `.js`, etc.).

### 2. Discover High-Priority Context Files
Run a single fast workspace file listing (excluding generated, dependency, and VCS folders such as `.git`, `.venv`, `node_modules`, `.pio`, `build`, `dist`, `__pycache__`) to locate high-priority context documents across the repository.

Prioritize files in this order:

1. **Project Requirements & Business Rules (Highest Priority)**
   - Product/project requirement docs: `*requirement*.md`, `*requirements*.txt` *(distinguish human requirement specs from Python dependency lists)*, `PRD*.md`, `*spec*.md`, `*challenge*.md`, `*reto*.md`, `*scope*.md`, `*user-stories*.md`, `*acceptance*.md`
   - Business logic & domain rules: `*business-rules*.md`, `*domain*.md`, `*policy*.md`, `*constraints*.md`, `*invariants*.md`
2. **Agent Governance & Engineering Rules**
   - `AGENTS.md`, `GEMINI.md`, `CLAUDE.md`, `.agents/rules/*.md`
   - `CONTRIBUTING.md`, `SECURITY.md`, Architecture Decision Records (`*adr*/*.md`, `docs/decisions/*.md`)
3. **Architecture, System Contracts & Hardware/Environment Specs**
   - Root and subproject `README.md` / `README` files, `ARCHITECTURE.md`, `DESIGN.md`, `docs/**/*.md`
   - System & hardware interface definitions (e.g., `platformio.ini`, pinout headers/maps like `Pinout.h`, API schemas, `docker-compose.yml`, `pyproject.toml`, `package.json`)

**Discovery Command Example (PowerShell / Windows):**
```powershell
Get-ChildItem -Recurse -File | Where-Object {
  $_.FullName -notmatch '\\(\.git|\.venv|node_modules|\.pio|build|dist|__pycache__)\\' -and
  ($_.Name -match '^(README|AGENTS|GEMINI|CLAUDE|ARCHITECTURE|DESIGN|PRD|CONTRIBUTING)' -or
   $_.Name -match '(requirement|rule|spec|business|reto|challenge|constraint|pinout|platformio\.ini)' -or
   $_.Extension -in @('.md', '.ini', '.yaml', '.yml'))
} | Select-Object FullName, Length
```

**Discovery Command Example (POSIX / bash):**
```bash
find . -type d \( -name .git -o -name .venv -o -name node_modules -o -name .pio -o -name build -o -name dist \) -prune -o \
  -type f \( -iname "*readme*" -o -iname "*requirement*" -o -iname "*rule*" -o -iname "*spec*" -o -iname "*business*" -o -iname "*arch*" -o -iname "*.md" -o -iname "platformio.ini" \) -print
```

### 3. Batch-Read & Internalize Rules Before Touching Code
Read all discovered high-priority files in parallel before opening or editing source code. Extract and verify:

- **Business Rules & Domain Invariants:** Mandatory behaviors, state transitions, safety/security rules, and edge cases that code changes must never violate.
- **Functional & Non-Functional Requirements:** Target features, communication protocols, performance/memory budgets, and hardware/pinout constraints.
- **Project Structure & Guardrails:** Multi-module boundaries (e.g., separate firmware modules or services), toolchain configs, and verification steps.

*Fallback when no dedicated requirement docs exist:* If the repository lacks explicit requirements or business-rule documents, note that absence and synthesize the baseline constraints from `.agents/rules/`, root/module `README` files, and project manifests (`platformio.ini`, `package.json`, `pyproject.toml`, header pin definitions) before inspecting implementation code.

### 4. Align Execution with Discovered Context
- Provide a brief summary (2–4 bullet points) of the active requirements, business rules, and constraints that govern the current task so the user can see what context was loaded.
- Proceed to read and modify code strictly within those boundaries.
- **Do not re-run** this discovery process in later turns of the same conversation unless the user explicitly asks to refresh project documentation or adds new specification files.
