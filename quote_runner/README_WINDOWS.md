# Regi quote runner (Windows PC)

Runs quotes that Regi hands it in a Chrome window with the DevTools port. The portal refuses a browser Playwright starts
(its edge answers "Access Denied"), so the runner starts the real chrome.exe the way a person would and attaches to that
window; if a debug Chrome is already open it uses that one and starts nothing. The window stays open and signed in between
runs. It only calls out to Regi. Nothing connects in to this PC.

One-time setup (about 10 minutes):
1. Install Python 3.12 and Google Chrome.
2. In a terminal inside the RegiManager folder: `py -m pip install -r quote_runner/requirements.txt`
3. In Regi admin, create a Runner device for the organization. The token is shown once.
4. `py -m quote_runner.save_secret token` (paste the token).
5. Create `%APPDATA%\regi-runner\config.json` with `{"url": "https://regimanager.com"}`. Optional keys: `cdp_url`
   (default `http://127.0.0.1:9222`), `chrome_profile_dir` (default `%APPDATA%\regi-runner\chrome-hand`),
   `launch_chrome` (default `true`; `false` attaches only and never starts Chrome itself).
6. In the Regi Progressive section: turn the login on.
7. Optional, for signing in by hand on any day: a desktop shortcut named "Progressive" with this target (all on one line):

   "C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="C:\Users\mystr\AppData\Roaming\regi-runner\chrome-hand" https://www.foragentsonly.com/

   If Chrome is installed under `C:\Program Files (x86)\...` or `%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe`,
   use that path instead. Pin the shortcut.
8. Start the runner: `py -m quote_runner.regi_runner`. Leave the window open, or add it to Task Scheduler at logon.

Before every quote: nothing. Press Run. If no debug Chrome is open the runner opens it and says so; if that window is not
signed in, the run stops with one sentence asking you to sign in there, and the next Run uses the session it now holds.
The runner never types the password.

Behaviour: one job at a time; stops at once on any captcha, verification, lockout or refused browser and tells Regi (the login is then locked until
someone checks it); asks for the login code in the Regi page; never retries in a loop; never creates quotes on its own.

The browser is the one you opened: the runner attaches to the tab on the portal and uses the session you signed in to, so no password is ever
typed by the program and no login code is asked for. Nothing here tries to pass a challenge: a page the portal refuses stops the run.

Stops you will see, each one plain and none of them the login's fault (they do not turn the login off):
- "Chrome is not open with the debugging port" - open the Progressive shortcut.
- "Chrome is open but it has no Progressive tab" - open the portal tab in that window.
- "The Progressive tab ... is on the sign-in page" - sign in in that window.
- "The Progressive tab is not on the page where a new quote starts" - put it on the page with the State box.

Every navigation goes over https, and a stored portal address of http:// is saved as https://, because the edge refuses a
plain-HTTP request outright.

If the portal itself stops a run (a captcha or a lockout), the login is turned off until a person checks it: open the
Progressive section in Regi and press "I checked the login, turn it back on".

Scout (look only, nothing is created): `py -m quote_runner.scout progressive-<User ID>`. Uses the same window the runner uses (open the shortcut first),
saves screenshots and a .json of the visible buttons, links, drop-down options and field labels for the login page, the page after sign-in and the
new-quote page, into `%APPDATA%\regi-runner\scout\<date-time>\`. Never clicks AUTO or Add Products to Quote. Files stay on this PC.
