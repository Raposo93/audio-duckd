"""Summarize bounded Discord measurements and suggest starting thresholds."""

from math import ceil, isfinite
from time import monotonic

from .monitor import POLL_SECONDS


def percentile(sorted_levels, fraction):
    return sorted_levels[ceil(fraction * len(sorted_levels)) - 1]


def poll_readings(monitor, stopped, seconds):
    deadline = monotonic() + seconds
    while not stopped.is_set() and monotonic() < deadline:
        reading = monitor.levels()
        if stopped.is_set() or monotonic() >= deadline:
            break
        yield reading
        stopped.wait(max(0, min(POLL_SECONDS, deadline - monotonic())))


def measure_phase(monitor, stopped, seconds):
    levels = []
    saw_stream = False
    errors = 0
    for reading in poll_readings(monitor, stopped, seconds):
        saw_stream |= bool(reading["streams"])
        errors += sum(stream["status"] == "error" for stream in reading["streams"])
        status = reading["status"]
        if status == "measured":
            level = reading["rms_dbfs"]
            levels.append(level)
            print(f"{level:.1f} dBFS", flush=True)
        elif status == "silent":
            levels.append(float("-inf"))
            print("Silence (-inf dBFS)", flush=True)
    return sorted(levels), saw_stream, errors


def summarize(phase, levels, saw_stream, errors, minimum):
    if not saw_stream:
        print(f"{phase}: no Discord playback streams found.", flush=True)
    if not levels:
        print(f"{phase}: no complete RMS windows received.", flush=True)
    else:
        print(
            f"{phase}: {len(levels)} readings, median {percentile(levels, 0.5):.1f} dBFS, "
            f"range {levels[0]:.1f} to {levels[-1]:.1f} dBFS.",
            flush=True,
        )
        if len(levels) < minimum:
            print(f"{phase}: at least {minimum} readings are required.", flush=True)
    if errors:
        print(f"{phase}: capture errors observed in {errors} stream polls.", flush=True)
    return len(levels) >= minimum and not errors


def calibrate(monitor, stopped, seconds, sample_interval):
    phases = [
        ("Background", "Keep the Discord call open and ask others to stay silent."),
        ("Speech", "Ask the other person to speak continuously at a normal level."),
    ]
    # Require at least half the expected readings, and enough for percentiles.
    minimum = max(5, ceil(seconds * 0.5 / max(sample_interval, POLL_SECONDS)))
    results = []
    valid = True
    for phase, instruction in phases:
        print(f"{phase}: {instruction} Measurement starts in 3 seconds.", flush=True)
        # Keep draining the capture during preparation to avoid a backlog.
        for _ in poll_readings(monitor, stopped, 3.0):
            pass
        if stopped.is_set():
            return False
        print(f"{phase}: measuring now.", flush=True)
        levels, saw_stream, errors = measure_phase(monitor, stopped, seconds)
        if stopped.is_set():
            return False
        results.append(levels)
        valid &= summarize(phase, levels, saw_stream, errors, minimum)

    if valid and suggest_thresholds(*results):
        print("Verify the suggested thresholds in --monitor-discord.", flush=True)
    else:
        print("No threshold recommendation. Repeat both phases with a stable capture "
              "and clearly separated background and speech levels.", flush=True)
    return True


def suggest_thresholds(background, speech):
    floor = percentile(background, 0.95)
    voice = percentile(speech, 0.20)
    if not isfinite(voice):
        return False
    if not isfinite(floor):
        floor = -90.0  # Practical reference for windows reporting digital silence.
    if voice - floor < 6.0:
        return False
    gap = voice - floor
    print(
        "To use these starting values, copy them into the discord object of your "
        "JSON config and pass --config FILE.\n"
        f'  "activation_threshold_dbfs": {floor + gap * 2 / 3:.1f},\n'
        f'  "deactivation_threshold_dbfs": {floor + gap / 3:.1f}',
        flush=True,
    )
    return True
