from unittest.mock import Mock, patch

import pytest

from audio_duckd.__main__ import main


def reading(status, level=None, *, has_stream=True):
    return {"streams": [{"status": status}] if has_stream else [],
            "status": status, "rms_dbfs": level}


@pytest.mark.parametrize("background,speech,expected", [
    (reading("measured", -60), reading("measured", -24), '"activation_threshold_dbfs": -36.0'),
    (reading("silent"), reading("measured", -30), '"activation_threshold_dbfs": -50.0'),
    (reading("measured", -35), reading("measured", -32), "No threshold recommendation"),
    (reading("silent"), reading("silent"), "No threshold recommendation"),
    (reading("no_samples", has_stream=False), reading("measured", -30), "no Discord playback streams"),
    (reading("no_samples"), reading("measured", -30), "no complete RMS windows"),
    (reading("error"), reading("measured", -30), "capture errors observed"),
])
def test_calibration_cli_uses_bounded_capture_and_never_writes(
    background, speech, expected, tmp_path, capsys,
):
    config = tmp_path / "config.json"
    original = '{"attenuation_factor": 0.3}\n'
    config.write_text(original, encoding="utf-8")
    now = 0.0
    stopped = Mock()
    stopped.is_set.return_value = False

    def wait(seconds):
        nonlocal now
        now += seconds

    stopped.wait.side_effect = wait
    backend, monitor = Mock(), Mock()
    monitor.levels.side_effect = lambda: background if now < 8 else speech
    with patch("sys.argv", ["audio-duckd", "--calibrate-discord", "5", "--config", str(config)]), \
         patch("audio_duckd.__main__.PulseBackend", return_value=backend), \
         patch("audio_duckd.__main__.DiscordMonitor", return_value=monitor), \
         patch("audio_duckd.__main__.Event", return_value=stopped), \
         patch("audio_duckd.calibration.monotonic", side_effect=lambda: now):
        assert main() == 0
    assert now == pytest.approx(16)
    output = capsys.readouterr().out
    assert expected in output
    if not expected.startswith('"activation'):
        assert '"activation_threshold_dbfs"' not in output
    backend.set_volume.assert_not_called()
    monitor.close.assert_called_once()
    backend.close.assert_called_once()
    assert config.read_text(encoding="utf-8") == original


@pytest.mark.parametrize("value", ["0", "61", "nan"])
def test_invalid_duration_fails_before_connecting(value):
    with patch("sys.argv", ["audio-duckd", "--calibrate-discord", value]), \
         patch("audio_duckd.__main__.PulseBackend") as backend, \
         pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    backend.assert_not_called()


@pytest.mark.parametrize("cancel", [False, True])
def test_sparse_or_cancelled_capture_does_not_recommend_thresholds(cancel, capsys):
    now = 0.0
    stopped = Mock()
    stopped.is_set.side_effect = lambda: cancel and now >= 4

    def wait(seconds):
        nonlocal now
        now += seconds

    stopped.wait.side_effect = wait
    backend, monitor = Mock(), Mock()
    monitor.levels.side_effect = lambda: (
        reading("measured", -24 if now >= 11 else -60)
        if int(now * 10) % 10 == 0 else reading("no_samples")
    )
    with patch("sys.argv", ["audio-duckd", "--calibrate-discord", "5"]), \
         patch("audio_duckd.__main__.PulseBackend", return_value=backend), \
         patch("audio_duckd.__main__.DiscordMonitor", return_value=monitor), \
         patch("audio_duckd.__main__.Event", return_value=stopped), \
         patch("audio_duckd.calibration.monotonic", side_effect=lambda: now):
        assert main() == 0
    output = capsys.readouterr().out
    assert '"activation_threshold_dbfs"' not in output
    if cancel:
        assert "Speech:" not in output
    else:
        assert "readings are required" in output
    monitor.close.assert_called_once()
    backend.close.assert_called_once()
