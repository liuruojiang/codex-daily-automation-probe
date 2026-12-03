# Post-close Cloudflare trigger

This Worker dispatches daily workflows through GitHub's `workflow_dispatch` API.
All times below are Beijing / Asia/Shanghai (UTC+8):

| Time | Days | Workflow | Native GitHub fallback |
| --- | --- | --- | --- |
| 05:30 | Every day | ETF / asset allocation | 06:00 |
| 09:00 | Every day | AI HOT | 09:30 |
| 16:00 | Monday–Friday | Microcap, close-confirmed | Existing schedule |
| 17:30, 18:30 | Monday–Friday | Sub-A, current-session close and follow-up mail | Existing Sub-A schedule |
| 20:00 | Monday–Friday | IC/IM v1.4, close-confirmed | Existing schedule |

The two research digests use `send_email: true`; the China-market digests retain
their publication-mode inputs. Cron expressions are UTC, so ETF's 21:30 UTC
trigger belongs to the following Beijing calendar day. Weekend ETF content rules
remain in the existing builder. Workflow concurrency and trusted daily delivery
evidence guard against duplicate mail when a fallback or retried dispatch fires.
An unknown send outcome blocks automatic retry; dispatch acceptance alone does
not prove SMTP acceptance or inbox delivery.

Deploy with the `GITHUB_TOKEN` Worker secret already set. The token needs only
Actions read/write access to `liuruojiang/codex-daily-automation-probe`.

Before enabling Sub-A, add `ASHARE_GITHUB_TOKEN` as a separate Worker secret.
It must be authenticated as the repository owner with Actions read/write on
`liuruojiang/multi-asset-allocation` only. Sub-A production stays in GitHub
and uses the same close-window guards, archive verification and mail receipts
as the native schedule. The Worker checks for the day's archive before a
dispatch and reconciles an ambiguous POST by its date and scheduled slot.

The combined 08:00/12:00 UTC expression keeps the existing Microcap and IC/IM
times while keeping the Worker at five Cron Triggers.
