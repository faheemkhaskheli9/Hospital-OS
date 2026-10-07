---
name: ship-feature
description: End-to-end loop for a Hospital-OS feature or fix - branch, plan, implement, test, independent review, TASKS.md entry, commit. Use when asked to build, add or fix something in Hospital-OS, or when invoked as /ship-feature <what to build>.
---

# Ship a Hospital-OS feature

The argument is what to build. Follow every step; don't skip review.

## 1. Understand
- Read `CLAUDE.md`, the relevant part of `docs/PRD.md`, and search
  `docs/TASKS.md` for the feature and for "Not covered yet" items it closes.
- If the change touches more than one app or adds a model, use the **Plan**
  agent and show the plan before writing code. If a product decision is
  genuinely open (who may do it, what happens on correction), ask.

## 2. Branch
`git switch -c feat/<short-name>` (or `fix/…`) from an up-to-date `main`.

## 3. Implement
- Models → migration (`makemigrations <app>`); hospital FK → RLS migration
  (CLAUDE.md rule 2).
- Views: `@require_perm`, scoped querysets, `AuditEvent` on reads and writes,
  `PATIENT_LINKS` entry for new patient-linked types.
- Templates extend the existing base; reuse the patterns in `templates/`.

## 4. Test
Use the **test-writer** agent for the new behaviour, then run
`python manage.py test` (full suite, ~12 s). The Stop hook also runs it
before you finish, so a red suite will send you back.

## 5. Review
Run the **hospital-reviewer** agent. Fix every Blocker and Should-fix, re-run
the tests, and run the reviewer again if you changed more than a few lines.

## 6. Document
Add a `docs/TASKS.md` entry under the right milestone, matching existing entries:
title, branch and date, **Why**, what changed, Tests (+N, new suite total),
**Not covered yet**. Update `README.md` "What works today" if user-visible.

## 7. Commit and report
One commit (or a few logical ones), `feat: …` / `fix: …`. Push the branch and
open a PR if the user asked for it. Report: what changed, test count, reviewer
verdict, and anything still not covered.
