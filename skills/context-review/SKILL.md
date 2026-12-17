---
name: context-review
description: "Use this skill to review code changes using jbcontext to trace local callers, implementations and tests"
---

## When to Use

- Before committing changes to understand what you're about to commit
- Reviewing pull requests or branches
- Understanding the impact of changes on the rest of the codebase

## Review Workflow

### 1. Check Current Changes

First, see what's changed:

```bash
git status
git diff                    # Unstaged changes
git diff --staged           # Staged changes
git diff main...HEAD        # All changes on current branch
```

### 2. Understand Changed Code Context

For changes in the current checkout, start at the changed declaration with `jbcontext explore --at path:line` or pass the symbol name. Use the reference next to the correct declaration, without brackets.

- Check affected consumers with `jbcontext callers <ref>` or `jbcontext references <ref>`.
- Check dependencies with `jbcontext callees <ref>` and overrides with `jbcontext implementations <ref>`.
- Find coverage with `jbcontext tests <ref>`. If you need more lines, read the test directly or use `jbcontext expand <test-ref> --budget 800`.

Choose only the checks relevant to the diff. Verify partial results with exact search. For deleted code or a different revision, inspect the corresponding diff and revision directly. References apply to the current worktree and become stale after edits.

If the CLI lacks `explore` or cannot write its local cache, use `jbcontext search "<behavior>"` for discovery, then read the relevant lines. Narrow a retry with `jbcontext search -p <directory> "<behavior>"`. Use `jbcontext search "<changed code>"` for similar patterns.

### 3. Review Checklist

For each change, verify:

- [ ] The change is consistent with similar patterns in the codebase
- [ ] All callers of modified functions will still work correctly
- [ ] Related tests exist and cover the changes
- [ ] The change doesn't reintroduce previously fixed bugs
