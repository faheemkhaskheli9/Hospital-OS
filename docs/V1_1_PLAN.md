# Hospital-OS — v1.1 Plan (proposed)

v1.0 is on `main` (the `v1.0.0` tag is still to be created). v1.1 turns the pilot into a product other hospitals can adopt: it closes
the "Not covered yet" notes that matter most at a live hospital, and adds what the pilot will ask for
first. Ranked by patient safety, then money, then running cost. Each item is one task in
[TASKS.md](TASKS.md), one commit, with tests, as before.

## 0. Pilot first (owner)
Run [GO_LIVE.md](GO_LIVE.md). Its issue log decides the final order below: a blocker found in the pilot
jumps the queue and ships as 1.0.x.

## 1. Clinical safety
| # | Task | Why |
|---|---|---|
| 1 | **NEWS2 escalation**: high/medium scores listed on the bed board and in the doctor's header (like critical results), with an acknowledge + "escalated to Dr X" record | Today the score is only seen by whoever opens the chart |
| 2 | **SpO₂ scale 2** per stay (doctor sets it for hypercapnic patients) | Scale 1 over-scores COPD patients and causes alarm fatigue |
| 3 | **Medication due list (MAR schedule)**: doses due/overdue per ward from the order's frequency | Nurses now see orders, not what is due this round |
| 4 | **Allergy classes table on `/settings/`** (admin-extendable cross-reactivity) | The built-in class list is fixed in code |
| 5 | **Lab result trend** per test per patient on the report (last 5 values) | Doctors compare by opening old reports |

## 2. Money
| # | Task | Why |
|---|---|---|
| 6 | **Discount approval request** (old 28): officer files, admin approves from a list | Admin re-enters discounts today |
| 7 | **Write-off cap** like the discount cap | Write-offs are uncapped |
| 8 | **Shift float counted by a supervisor** at shift start, carried to the close | Float is typed by the cashier |
| 9 | **Panel / corporate billing**: bill a company for its employees' visits, monthly statement | First thing private hospitals ask after cash billing |

## 3. Operations and security
| # | Task | Why |
|---|---|---|
| 10 | **2FA recovery codes** (10 one-time codes shown at setup) | A lost phone needs the admin or operator today |
| 11 | **Encrypted, verified backups**: `backup.sh` encrypts (age/gpg) and runs `pg_restore --list` on the file; `daily_check` fails on an unverified dump | Backups are plain dumps on the host |
| 12 | **Uptime and error alerts**: health check monitored externally, `daily_check` result e-mailed/SMSed to the operator | Someone must remember to look |
| 13 | **Cache-backed sign-in throttling** (Redis) for more than one app server | Lockout counts live in the database |
| 14 | **Change detail on remaining setup edits** (old 34) | Audit says "updated" without what |

## 4. Reports and daily use
| # | Task | Why |
|---|---|---|
| 15 | **OPD waiting-time report** (old 29) with CSV | Owners' first operational question |
| 16 | **Per-doctor and per-ward revenue / census** breakdowns | Report totals hide who and where |
| 17 | **Bed status history** so past occupancy is exact | Occupancy uses today's bed count |
| 18 | **Appointment and rebook SMS** (provider adapter, opt-in per patient) | Reception phones every rebook by hand |

## 5. Reach
| # | Task | Why |
|---|---|---|
| 19 | **Urdu UI** (Django i18n; patient-facing printouts bilingual) | English-only limits reception and patients |
| 20 | **Tablet layout** for ward rounds (chart, MAR, results) | Nurses chart at the bedside |
| 21 | **Self-service onboarding** for a new hospital (operator approves) | Each hospital needs shell access today |

## Exit criteria for v1.1
- Items 1–3, 6, 10–12 done; the rest ordered by the pilot's issue log.
- A second hospital onboarded on the same deployment without operator shell work beyond approval.
- CI green; load check still ≤ 1 s per page; restore drill passed with an encrypted backup.

## Not in v1.1
Unchanged from the PRD: insurance claims, HL7/FHIR, PACS, patient portal, payroll, general ledger, AI
decision support.
