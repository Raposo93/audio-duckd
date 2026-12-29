"""Save, proportionally attenuate and restore each target stream."""

from dataclasses import dataclass
import logging
from math import isclose
from time import monotonic

from .backend import AudioBackend, BackendDisconnected, BackendError, Stream
from .config import Config
from .detection import target_playback, linphone_active

log = logging.getLogger(__name__)


@dataclass
class VolumeRamp:
    target: float
    started: float
    original: tuple[float, ...]
    start: float = 1.0
    reached: float = 1.0

    def factor_at(self, now: float, duration: float) -> float:
        if not duration or now >= self.started + duration:
            return self.target
        progress = max(0.0, min(1.0, (now - self.started) / duration))
        return self.start + (self.target - self.start) * progress


class DuckingPolicy:
    def __init__(self, backend: AudioBackend, config: Config | None = None,
                 *, writes_suspended: bool = False):
        self.backend = backend
        self.config = config if config is not None else Config()
        self.saved: dict[tuple, tuple[float, ...]] = {}
        self.writes_suspended = writes_suspended
        self.causes = (False, False)
        self.ramps: dict[tuple, VolumeRamp] = {}
        self.ramping = False

    def _write(self, stream: Stream, volumes: tuple[float, ...], *, restoring: bool = False) -> bool:
        try:
            self.backend.set_volume(stream, volumes)
        except BackendDisconnected:
            raise
        except BackendError as exc:
            log.warning("Could not %s target identity=%s: %s",
                        "restore" if restoring else "attenuate", stream.identity, exc)
            return False
        return True

    def _duck_factor(self, original: tuple[float, ...]) -> float:
        factor = self.config.attenuation_factor
        if self.config.attenuation_mode == "fixed":
            peak = max(original, default=0.0)
            return factor / peak if peak > factor else 1.0
        return factor

    def refresh(self, *, discord_active: bool = False, restoring: bool = False,
                now: float | None = None) -> None:
        streams = self.backend.streams()
        targets = {s.identity: s for s in target_playback(streams, self.config)}
        # Do not transfer a disappeared stream volume to a new stream.
        self.saved = {key: value for key, value in self.saved.items() if key in targets}
        self.ramps = {key: ramp for key, ramp in self.ramps.items() if key in targets}
        self.ramping = False
        causes = (False, False) if restoring else (linphone_active(streams, self.config), discord_active)
        active = any(causes) and not self.writes_suspended
        if causes != self.causes:
            log.info("Ducking activity: linphone=%s discord=%s ducking=%s",
                     *causes, active)
            self.causes = causes
        if self.writes_suspended:
            return
        now = monotonic() if now is None else now
        duration = self.config.attenuation_ramp_seconds if active else self.config.restoration_ramp_seconds
        if restoring:
            duration = 0.0
        if not active:
            # Drop unfinished attacks that never changed a stream.
            self.ramps = {key: self.ramps[key] for key in self.saved}
        for key in targets if active else list(self.saved):
            stream = targets[key]
            ramp = self.ramps.get(key)
            # Before the first write, a manual change still belongs to the user.
            new_ramp = ramp is None or (key not in self.saved and ramp.original != stream.volumes)
            original = stream.volumes if new_ramp else ramp.original
            if len(original) != len(stream.volumes):
                log.warning("Could not %s target identity=%s: channel count changed "
                            "(saved=%s, current=%s)", "attenuate" if active else "restore",
                            key, len(original), len(stream.volumes))
                continue
            target = self._duck_factor(original) if active else 1.0
            if new_ramp:
                ramp = self.ramps[key] = VolumeRamp(target, now, original)
            if ramp.target != target:
                # Reverse from the last applied factor, including after a failed write.
                ramp.start = ramp.reached
                ramp.target = target
                ramp.started = now
            factor = ramp.factor_at(now, duration)
            if factor != target and ramp.start != target:
                self.ramping = True
            desired = tuple(v * factor for v in original)
            at_final_step = factor == target
            if stream.volumes == desired:
                ramp.reached = factor
            elif (not at_final_step or active and ramp.reached == target) and all(
                isclose(v, want, rel_tol=0, abs_tol=1 / 65536)
                for v, want in zip(stream.volumes, desired)
            ):
                continue  # Avoid writes below the server's volume resolution.
            else:
                try:
                    if not self._write(stream, desired, restoring=not active):
                        continue
                except BackendDisconnected:
                    # The server may have applied the write before the acknowledgement was lost.
                    self.saved[key] = original
                    raise
                if key not in self.saved:
                    log.info("Attenuating target id=%s, factor=%s", stream.index, target)
                    self.saved[key] = original
                ramp.reached = factor
            if not active and factor == 1.0:
                log.info("Restored target id=%s", stream.index)
                del self.saved[key]
                del self.ramps[key]
