"""Entry point: `python -m albie`."""

import logging
import sys

from albie.app import ALLOWED_UPDATES, build_application
from albie.config import ConfigError, load_settings
from albie.log import setup_logging
from albie.sheets import SchemaMismatch


def main() -> int:
    setup_logging()
    try:
        settings = load_settings()
    except ConfigError as exc:
        logging.getLogger("albie").error(str(exc))
        return 2  # systemd's RestartPreventExitStatus=2 stops a restart loop
    setup_logging(settings.log_level)

    app = build_application(settings)
    # run_polling handles SIGINT/SIGTERM: it stops fetching, finishes in-flight
    # handlers, then runs post_shutdown. Pending updates are kept, so messages
    # sent during a restart are processed once the bot is back.
    try:
        app.run_polling(allowed_updates=ALLOWED_UPDATES, drop_pending_updates=False)
    except SchemaMismatch as exc:
        logging.getLogger("albie").error(str(exc))
        return 2  # a person has to fix the Sheet; restarting won't help
    return 0


if __name__ == "__main__":
    sys.exit(main())
