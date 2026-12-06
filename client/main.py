#!/usr/bin/env python3
"""Entrypoint for the go_rsp desktop client."""

import logging
import sys

from PySide6.QtWidgets import QApplication

from rsp_client.gui import MainWindow
from rsp_client.player import PlayerController
from rsp_client.settings import Settings
from rsp_client.sync import SyncEngine


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    app = QApplication(sys.argv)
    app.setApplicationName("go_rsp")
    app.setApplicationDisplayName("go_rsp")
    app.setOrganizationName("go_rsp")

    settings = Settings()
    player = PlayerController()
    engine = SyncEngine(player, settings)
    window = MainWindow(engine, settings)

    app.aboutToQuit.connect(engine.shutdown)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
