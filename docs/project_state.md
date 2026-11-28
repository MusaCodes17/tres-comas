# Tres Comas — Project State

**Snapshot:** 2026-11-28. This is the perishable "what's true now" file. Refresh §2, §4 and §5 whenever a task ships or a blocker changes.

## 1. One-line state

T1–T6 done, plus the FX half of T7: scaffold, CI and deploy, schema, ledger and positions, F1 manual entry, the connection registry, F2 Wealthsimple CSV import with preview and dedup, and a daily Bank of Canada USD/CAD poll. The D-14 provider probe is built and waits on Musa running it on a laptop. The price half of T7 follows P-2.

## 2. Status

| Area | State |
| --- | --- |
| Spec | `docs/v1_spec.md`, dated 13 Nov 2026 |
| Docs spine | Done (AGENTS.md, invariants, decisions, architecture, roadmap, changelog, handover template) |
| Guardrails | `.claude/hooks/pre_guard.py` wired in `.claude/settings.json`, with unit tests |
| Skills | Project skills in `.claude/skills/` |
| Code / CI / deploy | Skeletons, CI and deploy job (T1). Deploy skips until the box is set up and secrets are added (architecture §10) |
| Schema | Ten tables, migration `0001`, append-only triggers (T2) |
| Services | `ledger` (sole writer) and `positions` (derivation) (T3); `auth`, `accounts`, `securities` (T4); `imports` (T5); `fx` (T7 FX half) |
| API + PWA | Login, accounts, securities, transactions (add, void, correct), positions; every route default-deny (T4). Connections screen: switch on/off, outbound log (T6). Import CSV panel on the account screen (T5). FX API `/api/fx/*` (no screen yet; CAD values arrive with prices) |
| Registry | `app/connections/` is the only outbound HTTP; `boc_valet` seeded disabled (T6); scopes may rename params and add constants (D-31); in-process scheduler polls FX weekdays 17:15 Toronto (D-32) |
| Test suite | Backend 432 passed; hook tests 16 passed; `vite build` clean; `alembic check` clean |

## 3. Shipped

- 2026-11-13 — Spec committed; docs spine and guardrails.
- 2026-11-13 — T1 scaffold, CI and deploy job.
- 2026-11-13 — T2 schema (D-15 to D-18).
- 2026-11-13 — T3 ledger write path and position derivation (D-19 to D-22).
- 2026-11-13 — T4 auth, accounts and manual-entry PWA (D-23 to D-25).
- 2026-11-13 — T6 connection registry and outbound log (D-26 to D-28); P-3 decided as D-29.
- 2026-11-13 — D-14 spike phase 1: provider desk research (EODHD, FMP shortlisted).
- 2026-11-28 — T5 Wealthsimple activity import (D-30).
- 2026-11-28 — Spike probe script and registry param renames (D-31).
- 2026-11-28 — T7 FX half: Bank of Canada poll, FX API (D-32).

## 4. Open questions and blockers

- **Docker image build unverified**: the build sandbox could not reach the Debian mirrors. The first deploy is the first real build.
- **Backups**: encrypted off-box backups are not built yet. Needed before real data goes in.
- **P-2 Market-data provider**: still open in the spec. Musa wants Canadian-market providers considered first. Desk research done; EODHD and FMP shortlisted. The probe script is built; Musa runs it on a laptop with free keys (how-to in `docs/spikes/price_provider.md`) and pastes the tables back. Blocks the price half of T7.
- **Import codes beyond BUY, SELL, DIV and RECALL/LOAN** (contributions, withdrawals, fees, interest, tax) are unknown, so a real file containing them is rejected with line numbers (D-30). Musa reports the codes seen and they get mapped. SELL's description format is assumed to mirror BUY's.
- **Switch on `boc_valet`** in the Connections screen for the FX poll to run (D-17).
- **Login on the box**: `TRES_COMAS_PASSWORD_HASH` must be added to the production `.env` (architecture §10 step 4) or login answers 503.
- **USD trades (D-22)**: still unconfirmed whether Wealthsimple reports USD-stock trades in USD or CAD. A CAD-reported USD trade is rejected by the currency check, not mis-recorded.

## 5. Next priorities

1. **Musa, on the laptop:** run the provider probe (EODHD, FMP) and paste the tables back, then decide P-2.
2. **Price half of T7** on the chosen provider, then CAD totals with the FX rate and its date (F3).
3. **First real import:** Musa previews the TFSA activity file; any unknown codes get mapped (D-30).
4. Musa: one-time box setup and GitHub deploy secrets (architecture §10); encrypted off-box backups before real data goes in.
