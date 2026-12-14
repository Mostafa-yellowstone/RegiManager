# Quote automation workflows

Import these files in n8n. Leave every workflow inactive until an owner turns automatic quoting on in RegiManager and a service token has been issued.

Django is the source of truth. A webhook response of 202 is not permission to run a quote. REGI-02 enqueues a job only when `automatic_execution_ready` is true.

## Credential

Create one n8n credential:

- Type: Header Auth
- Name: `REGI - Automation Service`
- Header name: `Authorization`
- Header value: `Bearer` plus the token printed once by `python manage.py issue_automation_service`

Do not paste that token into these JSON files. Do not put it in `N8N_QUOTE_INTAKE_KEY`.

`N8N_QUOTE_INTAKE_KEY` is the separate gateway key sent as `X-Regi-API-Key` from Django to n8n. `N8N_QUOTE_INTAKE_URL` is the production webhook URL of REGI-02:

`https://automation.regimanager.com/webhook/regi/v1/quotes/orchestrate`

The test URL (`/webhook-test/`) answers only while "Listen for test event" is on.

## Import order

Import in this order, then leave each workflow inactive. Do not paste tokens into the files. After import, open each HTTP Request node and select the credential named `REGI - Automation Service`. Imported workflow IDs change, so do not type an ID into Execute Sub-workflow.

1. REGI-06 — Automation Error Handler
2. REGI-01 — Quote Context Resolver
3. REGI-02 — Automatic Quote Orchestrator
4. REGI-04 — Human Action Notifications
5. REGI-05 — Quote Results Dispatcher
6. REGI-03 — Quote Job Status Monitor

After import:

1. On REGI-02, set the error workflow to REGI-06 using the workflow picker. Leave the field empty in the file on purpose.
2. Point `N8N_QUOTE_INTAKE_URL` at REGI-02's production webhook, not at a gateway that only returns HTTP 202. Django marks the event delivered only when that response contains `accepted: true` plus a `job_id` Django already stored, or a stop reason Django still agrees with. A bare 202 is retried, then failed.
3. REGI-03 calls Django itself on a one-minute schedule. It does not use a Wait node and it does not need REGI-04's workflow ID. REGI-04 is the same notice call behind a stable path, `regi/v1/quotes/attention`, if you want to invoke it separately.
4. REGI-05 only copies `request_id`, `job_id`, `quote_lead_id`, `status`, `result_kind`, and `human_action`. It does not write a quote option. `status` of `done` is not a final quote. Use `result_kind`: `final_quote`, `indicative`, `completed_without_quote`, `failed`, or `blocked`.

## Connections

1. Django writes the event in the same database transaction as the lead change, then posts `request_id`, `quote_lead_id`, `carrier`, and `insurance_type` to REGI-02. The same `request_id` is reused for every delivery attempt.
2. REGI-02 calls `POST /api/automation/quotes/resolve/`.
3. When Django says `automatic_execution_ready` is true, REGI-02 calls `POST /api/automation/quotes/jobs/` with header `Idempotency-Key` set to `request_id` and body `authorize_execution: true`. The header name is `Idempotency-Key`, not `X-Idempotency-Key`.
4. If Django refuses, REGI-02 returns `accepted: true` and `terminal` set to the first blocking code. It does not call the jobs endpoint again and it does not retry a carrier run.
5. If the jobs call fails, REGI-02 returns `accepted: false`. Django retries the webhook with backoff. It does not start the portal again.
6. REGI-03 polls `GET /api/automation/quotes/jobs/?limit=50` once per minute. The list is the organization's automatic jobs that are still open, plus jobs that reached `done`, `failed`, or `blocked` in the last 20 minutes. A notice is `POST /api/automation/quotes/jobs/<job_id>/attention/` with the action Django already computed. Django drops a repeat of the same job and action.
7. A person still handles `otp`, `answer`, `spend_approval`, `portal_review`, and `stale_review` in RegiManager. The notice links to the existing quote engine page and does not contain a login code or customer details.
8. REGI-06 records the workflow name and error message and stops.

REGI-01 is the same resolve call on its own, for a manual check. It never enqueues a job. The old validation gateway that answers HTTP 202 is not acknowledgement. Do not point the intake URL at it.

## What stays with a person

Login codes, MVR and CLUE charges, missing answers, portal challenges, CAPTCHA, and lockouts stay in RegiManager. These workflows do not approve spending and do not retry a blocked carrier job.
