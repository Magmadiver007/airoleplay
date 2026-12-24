import os
import signal
import threading

import pytest

from roleplay.db import connect
from roleplay.runtime import install_sigterm_handler


def test_sigterm_behaves_like_ctrl_c():
    previous = install_sigterm_handler()
    try:
        with pytest.raises(KeyboardInterrupt):
            signal.raise_signal(signal.SIGTERM)
    finally:
        signal.signal(signal.SIGTERM, previous)


def test_sigterm_handler_is_not_installed_outside_the_main_thread():
    result = []
    t = threading.Thread(target=lambda: result.append(install_sigterm_handler()))
    t.start()
    t.join()
    assert result == [None]


def test_database_folder_is_created_automatically(tmp_path):
    path = tmp_path / "data" / "deep" / "main.db"
    conn = connect(str(path))
    assert path.is_file()
    conn.close()
