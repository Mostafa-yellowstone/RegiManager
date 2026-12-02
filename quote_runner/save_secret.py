"""Save a secret in Windows Credential Manager on this PC. Typed at a hidden prompt, never printed or stored in a file.

  python -m quote_runner.save_secret token                  (the runner token from the Regi admin)
  python -m quote_runner.save_secret progressive-<userid>   (the Progressive password for that User ID)

For the token: extra spaces, quotes, line breaks or words around it are removed, the length is checked, and the token is
tested against Regi right away, so you know at once if it is right.
"""
import getpass
import json
import os
import sys
import urllib.error

import keyring

from .secret_clean import TOKEN_LEN, clean_plain, clean_token

if len(sys.argv) != 2:
    sys.exit(__doc__)
name = sys.argv[1]
raw = getpass.getpass(f"Value for {name} (hidden, paste then Enter): ")
if name == "token":
    value = clean_token(raw)
    if not value:
        sys.exit(f"That is not a full runner token. Received {len(raw.strip())} characters; a token is 'rgr_' plus 43 characters ({TOKEN_LEN} in all). "
                 "In Regi admin, click the token once to select all of it, copy, and try again. Nothing was saved.")
    keyring.set_password("regi-runner", name, value)
    print(f"Saved token {value[:4]}... ({len(value)} characters).")
    cfg_path = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "regi-runner", "config.json")
    try:
        base = (json.load(open(cfg_path)).get("url") or "").rstrip("/")
        from .regi_runner import RegiClient
        who = RegiClient(base, value).ping()
        print(f"Regi accepts it: device '{who['device']}', organization '{who['organization']}'.")
    except urllib.error.URLError as exc:
        print(f"Saved, but could not check with Regi: {exc}")
    except Exception as exc:
        print(f"Saved, but Regi did not accept it: {exc}")
else:
    keyring.set_password("regi-runner", name, clean_plain(raw))
    print(f"Saved {name} in Windows Credential Manager ({len(clean_plain(raw))} characters).")
