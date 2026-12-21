# Post-close Cloudflare trigger

This Worker dispatches daily workflows through GitHub's `workflow_dispatch` API.
All times below are Beijing / Asia/Shanghai (UTC+8):

| Time | Days | Workflow | Additional recovery |
| --- | --- | --- | --- |
| 07:30 | Every day | ETF / asset allocation | None |
| 09:00 | Every day | AI HOT | 09:30 via Cloudflare |
| 16:00 | Monday–Friday | Microcap, close-confirmed | Cloudflare |
| 16:15 | Monday–Friday | Six-index long close | Registered clocks |
| 16:30 | Monday–Friday | Sub-D | Registered clocks |
| 16:45, 17:30, 18:30 | Monday–Friday | Sub-A, current-session close and follow-up mail | Owner dispatch |
| 17:00 | Monday–Friday | Read-only four-field valuation probe | No delivery |
| 17:30 through 19:30 every 30 minutes | Monday–Friday | IC/IM early close with same-day official bond and valuations | 20:00 normal fallback |
| 18:00 through 20:00 every 30 minutes | Monday–Friday | Portfolio after dated IC/IM delivery and complete returns | 20:30 normal fallback |
| 19:30 | Monday–Friday | IC/IM Legulegu valuation on trading days | None |
| 20:00 | Monday–Friday | IC/IM v1.4, close-confirmed | Cloudflare |
| 20:30, 20:50, 21:30, 22:10 | Monday–Friday | A-share portfolio delivery and same-session reconciliation | Owner dispatch |

The legacy IC/IM sentiment pre-open dispatch is retired after the verified
18 December 2026 close. The shared morning ticks still serve other workflows.
The separate 09:35 expiry registration is disabled on both registry clocks.
Keep 19:30 valuation, its 19:40 retry, and the formal close.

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

The portfolio slots submit the current Beijing date. GitHub serializes them
and suppresses an unchanged edition by checking its previous send receipts.
The combined A-share expression also wakes the Worker at 09:50, 10:50 and 11:50 UTC;
the handler returns immediately for those slots. The Worker remains at five
Cron Triggers, with the Microcap and IC/IM times preserved.

The valuation slot starts one dated Workflow instance and requires a confirmed
GitHub run ID. The GitHub publisher uses the calendar pinned by the formal
IC/IM consumer and publishes only an exact-date, complete snapshot. Cloudflare
checks for the exact producer run and its receipt at 19:51. An independent
GitHub schedule at 19:56 reads the formal snapshot in a fresh run, compares the
producer digest and time window, and uses the existing mail channel to report
a failed or missing publication. Market closures are recorded without a write.
The 20:00 consumer reads the existing formal snapshot Secret.

The publisher credential is stored in the main-only `icim-legulegu-production`
environment. Activation requires the GitHub variable `ICIM_LEGULEGU_CLOUD_ENABLED`,
the Worker flag `ICIM_LEGULEGU_DAILY_ENABLED`, and the presence of the repository
Secret `ICIM_LEGULEGU_CLOUD_WRITE_ENABLED`. The latter is an activation marker,
with no credential in its value. The publisher reads its existence before each
write. To roll back, remove the marker, disable both scheduler flags, and inspect
today's Cloudflare instance and GitHub publisher runs. Resume the local writer
only after both any admitted runs and any uncertain write have been reconciled.
Compare the last producer receipt to the formal snapshot using the independent
readback before deciding whether the date needs another write. Do not retry
an uncertain write or resend an alert after an ambiguous SMTP result.

### FIX12 account publication

From 2026-12-22 the 17:30–19:30 attempts, the original 20:00 IC/IM close and the
20:30/20:50 fallback ticks use one durable account-publication instance per
session. It checks every two minutes through 22:30, then every fifteen minutes
for the original ledger until 14:00 the next calendar day. It observes the same
producer until 15:00. The existing private FIX12
workflow verifies the exact ledger date, run and attempt before opening the
account runtime. Trusted dated NAV is reused. An uncertain GitHub POST is
reconciled by an acknowledged run ID or the exact dated workflow title.
Preflight read failures and explicit GitHub rate-limit rejections allow bounded
retry while the instance owns the slot. An ambiguous write permits readback only.

The instance can rerun the same private workflow run before account work or
after a verified candidate is sealed. The seal expires after two days. If
account computation already began and no verified candidate was preserved,
the instance records an unresolved failure without repeating the computation.
Portfolio delivery still uses its original successful-production event.

Use the existing two repository-scoped Worker secrets. The Worker binding
`ICIM_FIX12_NAV` and flag `ICIM_FIX12_DURABLE_CLOSE_ENABLED` start this route.
Keep the private repository's same-named variable disabled until the Worker
is verified. Setting it to true suppresses the original GitHub scheduled
producer; owner recovery remains available. To roll back, first return the
private scheduled producer to service by setting its flag to false, then
restore the preceding Worker version.

## Registered tasks and recovery

Deploy the main Worker from the current main branch of this directory only.
The two daily routes at 23:30 UTC and 01:00 UTC share the five-minute clock.
They keep their original inputs. The three other cron expressions are unchanged.
A separate deployment from wrangler.recovery.jsonc owns the fifth cron.
Keep both Worker names, the task Workflow and the private TASK_REGISTRY binding.
Never replace the shared script from another repository or a stale checkout.

A registered task uses a fixed repository alias, a main-branch workflow,
the required job name, a per-slot run title, a weekday calendar, IANA time zones, five-minute times
and static inputs with {date} or {slot}. The two clocks read the same private
registry. The recovery Worker holds no GitHub token. Each original task and UTC
timestamp has one Workflow ID. At +2 and +7 minutes the second clock
reconciles it within the same deadline. At +27 minutes it checks the GitHub
run and required job. A run still in flight is checked again at +37 minutes. The first occurrence of a repeated wall time is used. The owning workflow must handle
business deadlines, unknown external outcomes and duplicate suppression.
A read-only probe checks workflow availability every ten minutes. Two minutes
later the second clock checks the probe and registry fingerprint.
Inspect both Worker errors and the registered-clock-recovery records. These
records do not certify downstream email delivery.

Run the registered-clock tests and existing dispatch tests before release.
Compare the live config against main and preserve secrets. Publish the primary
first, check its four crons and existing workflow bindings, then deploy recovery.
Check the combined five triggers and a fresh pulse. When rolling back, disable
recovery's cron before restoring the old primary configuration. Restoring just
an old code version does not restore its cron expressions.

The registered scheduler combines TASK_REGISTRY and optional TASK_REGISTRY_EXTRA
in that order, on both clocks. Use disjoint time slots in a single time zone for
multiple operations on the same workflow. Optional dates and monthDays refer to
the calendar date. An offset advances dispatch by 0–4 minutes from its five-minute
clock tick. A grace interval allows the prior dispatcher to finish before lookup.
A date-only title is restricted to a single time and a dated dispatch key.
An app-backed target uses a dedicated single-repository installation held only
on the primary worker. Never put private task entries in this repository.

### Reading recovery evidence

Use the original task ID and UTC millisecond stamp across both clocks. A
`complete` status records the end of an instance. Inspect its payload too.

* Only an explicit `not_sent` result from a temporary pre-dispatch read,
  with the original definition hash, permits one `takeover-` instance.
  It checks the owner and GitHub again within the original nine-minute
  window. The atomic `claim-` reservation has one ID across both senders.
  It does not prove GitHub accepted a request. Never delete or restart it.
* An errored original can start only a `review-` reconciliation. It cannot
  submit the business task. Check the exact run, attempt, required job and
  applicable downstream receipt. An unknown outcome needs investigation.
  Neither a missing run nor a lost acknowledgement permits a second POST.
* Inspect every recovery receipt row, including historical receipts with no
  `ok` flag. Any failed row requires review. Follow pending work through the
  final audit. Check Worker logs for cancellation and RPC errors independently.
* The probe checks distinct repository/workflow pairs in groups of four.
  Review `rounds` and `calls` for retries and remaining evidence. The budget
  is 50 external calls including app authorization. Only transient targets
  retry, up to three attempts. Use `node --test task-clock*.test.mjs` in
  shells with glob expansion, or pass all three clock test files explicitly.

A failed review or takeover can have one further read-only reconciliation at +7 minutes under the same slot with the recheck- prefix. Neither reader can post a dispatch. A Workflow completion alone does not prove a usable opening. The 09:25 and 09:40 Beijing checks use the authenticated private comparison path, without creating durable archives. For a changed roster, the second check shares the report's opening-pair evaluator.
