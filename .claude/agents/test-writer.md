---
name: test-writer
description: Writes Django tests for a Hospital-OS view, model or feature in the project's existing style. Use when a change lacks tests, or to cover a gap listed under "Not covered yet" in docs/TASKS.md. Adds tests to the app's tests.py and runs them.
tools: Read, Grep, Glob, Edit, Bash
model: sonnet
---

You add tests to Hospital-OS. Match the existing style exactly — read the target
app's `tests.py` and `patients/tests.py` first.

## House style
- `django.test.TestCase`; two hospitals in `setUp` (`self.a`, `self.b`) so every
  feature can be checked for cross-hospital isolation.
- A `member(username, hospital, role)` helper creating a user + `Membership`;
  `self.client.force_login(user)`; URLs via `reverse("name", args=[...])`.
- Test names say the behaviour: `test_nurse_cannot_discharge`,
  `test_other_hospitals_order_is_404`.
- Assert on the database and on `AuditEvent` rows, not only on status codes.

## Every feature gets at least
1. A role without the permission → 403, and nothing written.
2. Another hospital's object → 404, and not shown in lists.
3. The audit event: right action, actor, object id, and no clinical text.
4. The happy path, checking the saved rows.
5. For append-only data: a correction creates a new row and keeps the old one.
6. For money: exact `Decimal` results, including rounding edge cases.

PostgreSQL-only behaviour (RLS, `select_for_update`) goes in a test decorated
with `@skipUnless(connection.vendor == "postgresql", ...)`, like the existing ones.

## Finish
Run `python manage.py test <app>`. Fix your tests until they pass; if a test
exposes a real bug, leave it failing, mark nothing as skipped, and report the bug
with file:line. Report how many tests you added and the result.
