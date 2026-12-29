import json
from unittest.mock import Mock, patch

import pytest

from audio_duckd.__main__ import main
from audio_duckd.calibration import suggest_thresholds
from audio_duckd.config import DiscordConfig


def reading(status, level=None, *, has_stream=True):
    return {"streams": [{"status": status}] if has_stream else [],
            "status": status, "rms_dbfs": level}


@pytest.mark.parametrize("background,speech,expected", [
    (reading("measured", -60), reading("measured", -24), '"activation_threshold_dbfs": -36.0'),
    (reading("silent"), reading("measured", -30), '"activation_threshold_dbfs": -50.0'),
    (reading("measured", -35), reading("measured", -32), "no speech windows are sufficiently above"),
    (reading("silent"), reading("silent"), "digital silence 100.0%"),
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
        assert "No threshold recommendation" in output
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


@pytest.mark.parametrize("count,silent,residual,voice_floor,peak", [
    (151, 85, 25, -44.4, -22.8),
    (154, 38, 38, -44.4, -20.9),
])
def test_speech_estimate_tolerates_pauses_like_the_recorded_sessions(
    count, silent, residual, voice_floor, peak, capsys,
):
    # Representative counts and levels, rather than a reconstruction of the captures.
    silence = float("-inf")
    background = [silence] * (count - 5) + [-100] * 5
    useful = [voice_floor] * (count - silent - residual - 1) + [peak]
    speech = [silence] * silent + [-100] * residual + useful
    assert suggest_thresholds(background, speech, capture_valid=True)
    output = capsys.readouterr().out
    assert f"{len(useful)}/{count} useful windows" in output
    values = json.loads("{" + "\n".join(line.strip() for line in output.splitlines()
                                         if line.startswith('  "')) + "}")
    config = DiscordConfig(**values)
    assert config.activation_threshold_dbfs == -59.6
    assert config.deactivation_threshold_dbfs == -74.8


@pytest.mark.parametrize("total,peaks", [(154, 1), (154, 23), (20, 4)])
def test_isolated_peaks_and_insufficient_useful_speech_are_rejected(total, peaks, capsys):
    background = [-60] * total
    speech = [-56] * (total - peaks) + [-20] * peaks
    assert not suggest_thresholds(background, speech, capture_valid=True)
    output = capsys.readouterr().out
    assert f"{peaks}/{total} useful windows" in output
    assert "useful speech windows required" in output
    assert '"activation_threshold_dbfs"' not in output


@pytest.mark.parametrize("background_count,speech_count,emit_error,expected", [
    (149, 150, False, True),
    (120, 120, False, True),
    (119, 120, False, False),
    (120, 119, False, False),
    (35, 40, False, False),
    (149, 150, True, False),
])
def test_capture_coverage_with_interleaved_missing_windows(
    background_count, speech_count, emit_error, expected, capsys,
):
    from audio_duckd.calibration import calibrate

    now = 0.0
    stopped = Mock()
    stopped.is_set.return_value = False

    def wait(seconds):
        nonlocal now
        now += seconds

    stopped.wait.side_effect = wait
    # Cover every other poll, with an occasional missed or early window.
    background = dict(zip(range(0, 300, 2), [reading("silent")] * background_count))
    if 20 in background:
        background[21] = background.pop(20)
    speech = dict(zip(range(0, 300, 2), [reading("measured", -37.2)] * speech_count))
    for slot in list(speech)[-14:]:
        speech[slot] = reading("silent") if slot % 8 == 0 else reading("measured", -100)
    if emit_error:
        background[25] = reading("error")

    def get_levels():
        if 3 <= now < 18:
            return background.get(round((now - 3) / 0.05), reading("no_samples"))
        if 21 <= now < 36:
            return speech.get(round((now - 21) / 0.05), reading("no_samples"))
        return reading("no_samples")

    monitor = Mock()
    monitor.levels.side_effect = get_levels
    with patch("audio_duckd.calibration.monotonic", side_effect=lambda: now):
        assert calibrate(monitor, stopped, 15, 0.05)
    output = capsys.readouterr().out
    assert f"Background: {background_count} readings" in output
    assert f"Speech: {speech_count} readings" in output
    assert f"Speech: {speech_count - 14}/{speech_count} useful windows" in output
    assert ('"activation_threshold_dbfs"' in output) is expected
    if not expected and not emit_error:
        assert "at least 120 readings are required" in output
    if emit_error:
        assert "capture errors observed" in output
