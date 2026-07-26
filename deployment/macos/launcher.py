"""PyInstaller entry point for the macOS application."""

from idtracker_workflow_manager.mac_app import main


if __name__ == "__main__":
    raise SystemExit(main())
