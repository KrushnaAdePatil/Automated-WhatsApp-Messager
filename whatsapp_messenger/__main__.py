"""Module entrypoint for `python -m whatsapp_messenger`."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
