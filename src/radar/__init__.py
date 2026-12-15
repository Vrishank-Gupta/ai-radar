"""AI Radar: a personal AI & tech intelligence app."""


def main() -> None:
    import sys

    from radar.cli import main as cli_main

    sys.exit(cli_main())
