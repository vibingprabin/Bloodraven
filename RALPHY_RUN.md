# Ralphy Execution Commands for BloodravenSuiteNepse

Optimized for speed and efficiency using `ralphy` flags.

## 0. Setup (Required for Parallelism)
Ralphy's `--parallel` mode uses Git worktrees. You must initialize:
```bash
cd D:\Programs\ShareHubScraper
git init
git add .
git commit -m "Initial setup"
```

## 1. Authentication
```bash
opencode auth login
```

## 2. Optimized Run Commands

### Agent 1: Data Aggregation (Base Layer)
> **Optimization**: `--fast` skips lint/tests. `--parallel` allows simultaneous downloading/processing.
```bash
ralphy --prd "tasks1.md" \
       --model "gpt-4o" \
       --fast \
       --parallel --max-parallel 5
```

### Agent 2: Pattern Detection (Kimi)
> **Optimization**: Runs detection algorithms concurrently.
> **Dependency**: Run AFTER Agent 1.
```bash
ralphy --opencode --model "opencode/kimi-k2.5-free" \
       --prd "tasks2.md" \
       --fast \
       --parallel --max-parallel 3
```

### Agent 3: Visualization (GLM - Imperative)
> **Optimization**: Generates multiple dashboards at once.
> **Dependency**: Run AFTER Agent 2.
```bash
ralphy --opencode --model "opencode/glm-4.7-free" \
       --prd "tasks3.md" \
       --fast \
       --parallel --max-parallel 3
```

## Flag Explanation
- `--fast`: Skips `npm test` and linters (user requested).
- `--parallel`: Uses git worktrees to run multiple checklist items at once.
- `--opencode`: Activates the OpenCode engine.
- Default behavior: Auto-commits changes (preserved).
