"""Allow ``python -m lmr`` to invoke the CLI (Windows launchers use this).

Linux/macOS scripts call ``python -m lmr.cli`` directly, but scripts/start.bat
and scripts/start.ps1 call ``python -m lmr``; this shim makes both work.
"""
from .cli import main

if __name__ == "__main__":
    main()
