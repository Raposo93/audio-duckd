"""Detect Linphone presence and Discord activity."""

from .backend import Stream
from .config import Config, DiscordConfig


def linphone_active(streams: list[Stream], config: Config) -> bool:
    return any(stream.binary in config.applications.linphone for stream in streams)


def target_playback(streams: list[Stream], config: Config) -> list[Stream]:
    return [s for s in streams if s.direction == "playback" and config.is_target(s.binary)]


class DiscordActivity:
    """Apply hysteresis to fresh RMS readings within one audio session."""

    def __init__(self, config: DiscordConfig):
        self.config = config
        self.active = False
        self.freshness = max(0.15, 3 * config.sample_interval_seconds)
        self.streams = set()
        self.levels = {}
        self.pending = None
        self.since = 0.0
        self.confirmed = 0.0

    def update(self, streams: list[dict], now: float) -> bool:
        keys = {(tuple(stream["identity"]), stream["sink"]) for stream in streams}
        if keys != self.streams and self.pending != "unavailable":
            self.pending = None
        self.streams = keys
        self.levels = {
            key: (level, observed) for key, (level, observed) in self.levels.items()
            if key in keys and now - observed <= self.freshness
        }
        fresh = []
        for stream in streams:
            key = tuple(stream["identity"]), stream["sink"]
            status = stream["status"]
            if status == "error":
                self.levels.pop(key, None)
            elif status in ("measured", "silent"):
                level = stream["rms_dbfs"] if status == "measured" else float("-inf")
                self.levels[key] = (level, now)
                fresh.append(level)

        if not self.active:
            threshold = self.config.activation_threshold_dbfs
            qualifies = any(level >= threshold for level, _ in self.levels.values())
            confirmed = any(level >= threshold for level in fresh)
            self._transition("attack" if qualifies else None, confirmed,
                             self.config.attack_seconds, now)
        else:
            threshold = self.config.deactivation_threshold_dbfs
            if any(level > threshold for level, _ in self.levels.values()):
                self.pending = None
            elif not keys or len(self.levels) != len(keys):
                self._transition("unavailable", True, self.config.release_seconds, now)
            else:
                self._transition("quiet", bool(fresh), self.config.release_seconds, now)
        return self.active

    def _transition(self, kind, confirmed, duration, now):
        if kind != self.pending or (
            kind != "unavailable" and now - self.confirmed > self.freshness
        ):
            self.pending = None
        # A cached window can bridge a short gap but cannot confirm a transition.
        if kind is None or not confirmed:
            return
        if self.pending is None:
            self.pending, self.since = kind, now
        self.confirmed = now
        if now >= self.since + duration:
            self.active = not self.active
            self.pending = None
