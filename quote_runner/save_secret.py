"""Save a secret in Windows Credential Manager on this PC. Typed at a hidden prompt, never printed or stored in a file.

  python -m quote_runner.save_secret token                  (the runner token from the Regi admin)
  python -m quote_runner.save_secret progressive-<userid>   (the Progressive password for that User ID)
"""
import getpass
import sys

import keyring

if len(sys.argv) != 2:
    sys.exit(__doc__)
keyring.set_password("regi-runner", sys.argv[1], getpass.getpass(f"Value for {sys.argv[1]} (hidden): "))
print("Saved in Windows Credential Manager.")
