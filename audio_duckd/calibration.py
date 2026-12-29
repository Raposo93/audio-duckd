"""Summarize bounded Discord measurements and suggest starting thresholds."""

from math import ceil, isfinite
from time import monotonic

from .monitor import POLL_SECONDS

MIN_SEPARATION_DB = 6.0
MIN_USEFUL_WINDOWS = 5
MIN_USEFUL_PERCENT = 15
MIN_CAPTURE_COVERAGE = 0.4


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
            f"range {levels[0]:.1f} to {levels[-1]:.1f} dBFS, "
            f"digital silence {levels.count(float('-inf')) / len(levels):.1%}.",
            flush=True,
        )
        if len(levels) < minimum:
            print(f"{phase}: at least {minimum} readings are required.", flush=True)
    if errors:
        print(f"{phase}: capture errors observed in {errors} stream polls.", flush=True)
    return saw_stream and len(levels) >= minimum and not errors


def calibrate(monitor, stopped, seconds, sample_interval):
    phases = [
        ("Background", "Keep the Discord call open and ask others to stay silent."),
        ("Speech", "Ask the other person to speak naturally at a normal level."),
    ]
    # Allow for occasional missed windows when capture and polling alternate.
    minimum = max(5, ceil(seconds * MIN_CAPTURE_COVERAGE / max(sample_interval, POLL_SECONDS)))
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

    if suggest_thresholds(*results, capture_valid=valid):
        print("Verify the suggested thresholds in --monitor-discord.", flush=True)
    return True


def suggest_thresholds(background, speech, *, capture_valid):
    if not background:
        print("No threshold recommendation: background reference unavailable.", flush=True)
        return False
    floor = percentile(background, 0.95)
    if floor == float("-inf"):
        floor = -90.0  # Practical reference for windows reporting digital silence.
    useful = [level for level in speech
              if isfinite(level) and level >= floor + MIN_SEPARATION_DB]
    minimum = max(MIN_USEFUL_WINDOWS, ceil(len(speech) * MIN_USEFUL_PERCENT / 100))
    print(
        f"Speech: {len(useful)}/{len(speech)} useful windows at least "
        f"{MIN_SEPARATION_DB:g} dB above the background reference ({floor:.1f} dBFS).",
        flush=True,
    )
    if not capture_valid:
        print("No threshold recommendation: see the capture problems above.", flush=True)
        return False
    if not useful:
        print("No threshold recommendation: no speech windows are sufficiently above "
              "the background.", flush=True)
        return False
    if len(useful) < minimum:
        print(
            f"No threshold recommendation: {minimum} useful speech windows required "
            f"(at least {MIN_USEFUL_WINDOWS} and {MIN_USEFUL_PERCENT}% of speech readings).",
            flush=True,
        )
        return False
    voice = percentile(useful, 0.20)
    gap = voice - floor
    print(
        "To use these starting values, copy them into the discord object of your "
        "JSON config and pass --config FILE.\n"
        f'  "activation_threshold_dbfs": {floor + gap * 2 / 3:.1f},\n'
        f'  "deactivation_threshold_dbfs": {floor + gap / 3:.1f}',
        flush=True,
    )
    return True
