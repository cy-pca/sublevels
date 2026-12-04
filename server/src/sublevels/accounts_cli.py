"""`sublevels accounts`'s entry point (bin/sublevels runs `python -m sublevels.accounts_cli`).

Not `-m sublevels.nmdc.accounts`: importing the sublevels.nmdc package imports that module (hub.py
uses it) before runpy runs it as __main__, and Python warns that it was "found in sys.modules".
"""

from sublevels.nmdc.accounts import main

if __name__ == "__main__":
    raise SystemExit(main())
