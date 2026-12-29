from unittest.mock import patch
from uuid import uuid4

from audio_duckd.__main__ import acquire_controller_lock, main


def test_second_controller_is_rejected_before_backend_access_and_inspect_stays_available():
    with patch("audio_duckd.__main__.os.getuid", return_value=uuid4().hex), \
         patch("audio_duckd.__main__.PulseBackend") as backend:
        with acquire_controller_lock():
            with patch("sys.argv", ["audio-duckd"]):
                assert main() == 1
            backend.assert_not_called()
            backend.return_value.streams.return_value = []
            with patch("sys.argv", ["audio-duckd", "--inspect"]):
                assert main() == 0
            backend.assert_called_once()
        with acquire_controller_lock():
            pass
