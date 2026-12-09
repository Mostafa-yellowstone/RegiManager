# Regi quote runner (Windows PC)

Opens the Progressive agent portal in Chrome on this PC and runs quotes that Regi hands it, one at a time.
It only calls out to Regi. Nothing connects in to this PC. The Progressive password stays on this PC.

One-time setup (about 10 minutes):
1. Install Python 3.12 (3.13 or 3.14 may also work, 3.12 is the tested one) and Google Chrome. Download the RegiManager folder (git clone or zip of the runner-v1 branch).
2. In a terminal inside that folder: `py -m pip install -r quote_runner/requirements.txt`
3. In Regi admin, create a Runner device for the organization. The token is shown once.
4. `py -m quote_runner.save_secret token` (paste the token), then `py -m quote_runner.save_secret progressive-<User ID>` (type the Progressive password).
5. Create `%APPDATA%\regi-runner\config.json` with `{"url": "https://regimanager.com"}`. Optional keys: `profile_dir` (the saved Chrome profile),
   `locale` (default `en-US`), `timezone` (default `America/New_York`). Keep the locale and the timezone matching the office, not the country the
   computer is set to: the portal compares them with the address the computer connects from.
6. In the Regi Progressive section: tick "password is on the runner PC", turn the login on.
7. Start: `py -m quote_runner.regi_runner`. Leave the window open, or add it to Task Scheduler at logon. Start one copy only: a second one cannot
   use the same Chrome profile.

Behaviour: one job at a time; stops at once on any captcha, verification, lockout or refused browser and tells Regi (the login is then locked until
someone checks it); asks for the login code in the Regi page; never retries in a loop; never creates quotes on its own.

The browser is started the way the agent's own Chrome is started by hand: the PC's installed Chrome, a real maximized window, no automation switch,
and the saved profile in `%APPDATA%\regi-runner\chrome-profile`, so the portal session survives between runs and most runs need no login at all.
When the profile still holds the session the login step is skipped, so no password is typed and no code is asked for. Nothing here tries to pass a
challenge: a page the portal refuses stops the run.

If Regi says the portal refused this browser: the run stops before anything is typed and the message says so (the page title is named, for example
"Access Denied"). The runner sets that Chrome profile aside by itself, so the next run starts from a clean browser; nothing is lost, because a
refused profile holds no session. The refusal is the portal's browser check, not a wrong password, so the login is not locked by it.

Scout (look only, nothing is created): `py -m quote_runner.scout progressive-<User ID>`. Uses the same browser and the same saved profile as the runner,
so a sign-in here is the sign-in the runner then reuses. Signs in once (type the e-mailed passcode in the window),
saves screenshots and a .json of the visible buttons, links, drop-down options and field labels for the login page, the page after sign-in and the
new-quote page, into `%APPDATA%\regi-runner\scout\<date-time>\`. Never clicks AUTO or Add Products to Quote. Files stay on this PC.
