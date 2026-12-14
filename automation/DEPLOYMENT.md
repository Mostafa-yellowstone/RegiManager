# Quote automation deployment

This is the order to use when you choose to ship Phase 01.2. Do not run it until you mean to. Nothing in this file has been executed against production.

The GitHub Action `.github/workflows/autodeploy.yml` is the live deploy path. On a push to `main` it runs `python manage.py test core` on SQLite, then SSHs to the server and does this:

1. `cd "$HOME/RegiManager"`
2. `git fetch origin main`
3. `git reset --hard origin/main`
4. `git clean -fd -- core/migrations`
5. `bash -l /home/Projects/sc.sh`
6. `bash "$HOME/RegiManager/scripts/install_quote_browser.sh"`
7. `sudo systemctl restart regimanager.service`
8. `curl` `https://www.regimanager.com/healthz/`

`sc.sh` is not in this repository. Read it on the server before a deploy. This runbook assumes it might restart processes and might not migrate. The Action does not show a `migrate` step of its own.

Confirm the account, the checkout path, and the database name on the server. Do not copy them from this file. The Action uses `$HOME/RegiManager` and the unit name `regimanager.service`.

## Before the push

1. Save a database backup with the server's own backup tool. Use the database named by `DB_NAME` in the server environment. Do not run the backup against a different database, and do not paste the backup into chat.
2. On the server, `git status` inside the checkout. `git reset --hard` drops uncommitted code. `git clean -fd -- core/migrations` deletes migration files that are not in git. Copy anything you need off the server first.
3. Leave automatic quoting off. The policy defaults to off, and this deploy must not turn it on.
4. Do not import or activate the n8n workflows until the app is migrated and a token has been issued.

## Migrations

The new code needs these migrations, in order:

- `core/migrations/0244_automation_service.py`
- `core/migrations/0245_quote_automation_policy.py`
- `core/migrations/0246_quote_automation_delivery.py`

0246 adds delivery attempts on the outbox and an `automatic` flag on quote jobs. Existing jobs stay manual because the flag defaults to false.

Apply them before the new process starts serving requests. If `sc.sh` migrates and the Action restarts only after that, the current Action order is safe. If `sc.sh` does not migrate, do not let the Action restart the service on this push. Run the migrate yourself first, from the checkout, with the server's environment loaded:

```bash
cd "$HOME/RegiManager"
python manage.py migrate core 0246 --plan
python manage.py migrate
python manage.py check
```

Then let the service restart.

`python manage.py check` must finish with no issues. `migrate --plan` must list only the three migrations above if they are not already applied. Stop if it wants to migrate anything else you did not review.

## After the app is up

Issue one automation token. It is printed once. Put it in the n8n credential, not in git and not in the intake key.

```bash
cd "$HOME/RegiManager"
python manage.py issue_automation_service --organization-id ORGANIZATION_ID --name n8n
```

Set these on the web process environment, then restart `regimanager.service` so it sees them:

- `N8N_QUOTE_INTAKE_URL` — REGI-02 production webhook, `https://automation.regimanager.com/webhook/regi/v1/quotes/orchestrate`
- `N8N_QUOTE_INTAKE_KEY` — the n8n header value for `X-Regi-API-Key`

Do not point the URL at the old gateway that only returns HTTP 202. Django will keep the event pending and then fail it.

## Worker

Celery is installed, and the Action does not restart a Celery worker. Delivery uses this command, which also records human-action notices:

```bash
cd "$HOME/RegiManager"
python manage.py dispatch_quote_automation
```

Run it every minute as the same user that runs the web app, with the same environment file. A timer you install yourself, not as part of this change:

```ini
[Unit]
Description=Deliver RegiManager quote automation events

[Service]
Type=oneshot
WorkingDirectory=/REPLACE/WITH/HOME/RegiManager
EnvironmentFile=/REPLACE/WITH/HOME/RegiManager/.env
ExecStart=/REPLACE/WITH/PYTHON manage.py dispatch_quote_automation
```

```ini
[Unit]
Description=Run RegiManager quote automation delivery every minute

[Timer]
OnBootSec=30
OnUnitActiveSec=60
AccuracySec=10
Persistent=true

[Install]
WantedBy=timers.target
```

Name the units on the server. Do not start them until the migrations are applied and the intake URL is set. The command does not open a carrier portal.

## n8n

Import in this order and leave every workflow inactive. Details are in `automation/n8n/README.md`.

1. REGI-06 — Automation Error Handler
2. REGI-01 — Quote Context Resolver
3. REGI-02 — Automatic Quote Orchestrator
4. REGI-04 — Human Action Notifications
5. REGI-05 — Quote Results Dispatcher
6. REGI-03 — Quote Job Status Monitor

Select the credential `REGI - Automation Service` on each HTTP Request node. Set REGI-02's error workflow to REGI-06 in the picker. Do not type a workflow ID from this repository into a node.

## Smoke tests

Use a token and a lead in a test organization. Do not turn the policy on yet.

1. `curl -sS -H 'Accept: application/json' --max-time 15 https://www.regimanager.com/healthz/`
2. `POST /api/automation/quotes/resolve/` without a token. Expect 401.
3. `POST /api/automation/quotes/resolve/` with the token and a lead from another organization. Expect 404.
4. `POST /api/automation/quotes/jobs/` with `authorize_execution` true while the policy is off. Expect 403 `automation_disabled`. No quote job is created.
5. `python manage.py dispatch_quote_automation` prints `claimed=0 notices=0` when nothing is pending.

## Mocked end-to-end

On a machine that is not production, with `N8N_QUOTE_INTAKE_URL` pointed at a listener you control:

1. Turn the policy on for that test organization only.
2. Create one new personal-auto lead with the fields the quote page already requires.
3. Confirm one outbox row, `request_id` `auto-<lead id>-1`, and a body with only `request_id`, `quote_lead_id`, `carrier`, and `insurance_type`.
4. Reply with HTTP 202 and no `accepted` field. The row stays pending.
5. Reply with `accepted: true` and a `job_id` only after Django has that job. The row becomes sent.
6. Confirm the job is `automatic`, `spend_approved` is false, and the runner has not been told to approve an MVR charge.

## Controlled pilot

1. One organization. The owner turns automatic quoting and Progressive personal auto on in Quote automation.
2. The office runner is online. The Progressive login is enabled and not locked.
3. Create one new lead after the switch is on. Do not expect leads that already existed to start.
4. Watch that one job. A person still types the login code and still approves any MVR or CLUE charge.
5. If the portal shows a challenge, the job stops. Do not retry it.

## Rollback and emergency stop

Emergency stop, from Quote automation: turn Automatic quoting off.

That skips pending events and marks unclaimed automatic jobs failed before the runner starts them. It does not cancel a browser session that already started. Manual quoting still runs. Login codes, spend approval, pacing, and portal stops stay in place.

To roll the code back: turn the switch off, check out the previous revision, restart `regimanager.service`, and leave the new tables in place. Do not reverse 0244, 0245, or 0246 if any automation rows exist.
