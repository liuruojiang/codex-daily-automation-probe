# Post-close Cloudflare trigger

This Worker dispatches daily workflows through GitHub's `workflow_dispatch` API.
All times below are Beijing / Asia/Shanghai (UTC+8):

| Time | Days | Workflow | Native GitHub fallback |
| --- | --- | --- | --- |
| 07:30 | Every day | ETF / asset allocation | None |
| 09:00 | Every day | AI HOT | 09:30 |
| 16:00 | Monday–Friday | Microcap, close-confirmed | Existing schedule |
| 17:30, 18:30 | Monday–Friday | Sub-A, current-session close and follow-up mail | Owner dispatch |
| 19:30 | Monday–Friday | IC/IM Legulegu valuation on trading days | None |
| 20:00 | Monday–Friday | IC/IM v1.4, close-confirmed | Existing schedule |
| 20:30, 20:50 | Monday–Friday | A-share portfolio, first delivery and same-day follow-up | Owner dispatch |

The two research digests use `send_email: true`; the China-market digests retain
their publication-mode inputs. Cron expressions are UTC, so ETF's 23:30 UTC
trigger belongs to the following Beijing calendar day. Weekend ETF content rules
remain in the existing builder. Cloudflare is the only scheduled trigger for
ETF. Email runs before 07:30 Beijing fail before collection, and manual
validation-only runs can run at any time. Workflow concurrency and trusted
daily delivery evidence guard against duplicate mail on repeated dispatches.
An unknown send outcome blocks automatic retry; dispatch acceptance alone does
not prove SMTP acceptance or inbox delivery.

Deploy with the `GITHUB_TOKEN` Worker secret already set. The token needs only
Actions read/write access to `liuruojiang/codex-daily-automation-probe`.

Before enabling Sub-A or portfolio delivery, add `ASHARE_GITHUB_TOKEN` as a separate Worker secret.
It must be authenticated as the repository owner with Actions read/write on
`liuruojiang/multi-asset-allocation` only. Sub-A production stays in GitHub
and uses the same close-window guards, archive verification and mail receipts
as the native schedule. The Worker checks for the day's archive before a
dispatch and reconciles an ambiguous POST by its date and scheduled slot.
At 18:30, a successful archive with no verified SMTP result triggers GitHub's
Sub-A mail recovery. GitHub checks the exact report identity and unresolved
send intent before any new SMTP transaction.

Both portfolio slots submit the current Beijing date. GitHub serializes them
and suppresses an unchanged edition by checking its previous send receipts.
The combined A-share expression also wakes the Worker at 09:50, 10:50 and 11:50 UTC;
the handler returns immediately for those slots. The Worker remains at five
Cron Triggers, with the Microcap and IC/IM times preserved.

The valuation slot starts one dated Workflow instance. The GitHub workflow
runs an official trading-day check before collection and publishes only an
exact-date, complete snapshot. Before activation, verify both the read-only
preflight and the isolated Secrets permission check. The publisher credential
is stored in the main-only `icim-legulegu-production` environment. Set
`ICIM_LEGULEGU_CLOUD_ENABLED` in GitHub and `ICIM_LEGULEGU_DAILY_ENABLED`
on the Worker to activate. The 20:00 digest still reads the formal snapshot
Secret. Roll back by disabling the cloud publisher before resuming the local
schedule.
