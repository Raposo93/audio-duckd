from audio_duckd.config import DiscordConfig
from audio_duckd.detection import DiscordActivity


def reading(level=None, *, status=None, index=1, sink=3):
    return {"identity": ("playback", index, 7, "42", "Discord"), "sink": sink,
            "status": status or ("no_samples" if level is None else "measured"),
            "rms_dbfs": level}


def test_background_and_short_peaks_do_not_activate():
    detector = DiscordActivity(DiscordConfig())
    for now, level in [(0, -55), (0.05, -20), (0.10, -20), (0.15, -42), (0.20, -40)]:
        assert not detector.update([reading(level)], now)
    assert not detector.update([reading(-40)], 0.30)
    assert detector.update([reading(-40)], 0.36)


def test_missing_windows_bridge_short_gaps_but_cannot_complete_attack():
    detector = DiscordActivity(DiscordConfig())
    assert not detector.update([reading(-20)], 0)
    assert not detector.update([reading()], 0.05)
    assert not detector.update([reading(-20)], 0.10)
    assert not detector.update([reading()], 0.15)
    assert detector.update([reading(-20)], 0.20)


def test_stale_windows_and_replacement_do_not_inherit_attack():
    detector = DiscordActivity(DiscordConfig())
    assert not detector.update([reading(-20)], 0)
    assert not detector.update([reading(-20)], 0.30)
    assert not detector.update([reading(-20)], 0.40)
    assert not detector.update([reading(-20, sink=4)], 0.46)
    assert not detector.update([reading(-20, sink=4)], 0.55)
    assert detector.update([reading(-20, sink=4)], 0.62)


def test_intermittent_speech_and_dead_band_hold_until_sustained_silence():
    detector = DiscordActivity(DiscordConfig(attack_seconds=0, release_seconds=0.25))
    assert detector.update([reading(-40)], 0)
    assert detector.update([reading(status="silent")], 0.10)
    assert detector.update([reading(-20)], 0.20)
    assert detector.update([reading(-45)], 0.25)
    assert detector.update([reading(-42)], 0.35)
    assert detector.update([reading(status="silent")], 0.50)
    assert detector.update([reading()], 0.55)
    assert detector.update([reading(status="silent")], 0.60)
    assert detector.update([reading(status="silent")], 0.70)
    assert detector.update([reading()], 0.75)
    assert not detector.update([reading(status="silent")], 0.80)


def test_silence_in_one_stream_does_not_override_recent_voice_in_another():
    detector = DiscordActivity(DiscordConfig(attack_seconds=0, release_seconds=0))
    silent = reading(status="silent", index=2)
    assert detector.update([reading(-20), silent], 0)
    assert detector.update([reading(), silent], 0.10)
    assert not detector.update([reading(status="silent"), silent], 0.11)


def test_stream_disappearance_and_failed_capture_release_after_grace_period():
    detector = DiscordActivity(DiscordConfig(attack_seconds=0, release_seconds=0.25))
    assert detector.update([reading(-20)], 0)
    assert detector.update([], 0.10)
    assert detector.update([reading(-20, index=2)], 0.20)
    assert detector.update([reading(status="error", index=2)], 0.30)
    assert detector.update([], 0.40)
    assert not detector.update([], 0.56)


def test_stale_active_sample_eventually_releases_without_measured_silence():
    detector = DiscordActivity(DiscordConfig(attack_seconds=0, release_seconds=0.25))
    assert detector.update([reading(-20)], 0)
    assert detector.update([reading()], 0.10)
    assert detector.update([reading()], 0.20)
    assert detector.update([reading()], 0.40)
    assert not detector.update([reading()], 0.46)


def test_equal_thresholds_allow_only_one_transition_per_update():
    detector = DiscordActivity(DiscordConfig(
        activation_threshold_dbfs=-40, deactivation_threshold_dbfs=-40,
        attack_seconds=0, release_seconds=0,
    ))
    assert detector.update([reading(-40)], 0)
    assert detector.update([reading()], 0.05)
    assert not detector.update([reading(-40)], 0.10)
