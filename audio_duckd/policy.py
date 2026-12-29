"""Save, proportionally attenuate and restore each target stream."""

import logging
from math import isclose

from .backend import AudioBackend, BackendDisconnected, BackendError, Stream
from .config import Config
from .detection import target_playback, linphone_active

log = logging.getLogger(__name__)


class DuckingPolicy:
    def __init__(self, backend: AudioBackend, config: Config | None = None,
                 *, writes_suspended: bool = False):
        self.backend = backend
        self.config = config if config is not None else Config()
        self.saved: dict[tuple, tuple[float, ...]] = {}
        self.writes_suspended = writes_suspended
        self.causes = (False, False)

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

    def refresh(self, *, discord_active: bool = False, restoring: bool = False) -> None:
        streams = self.backend.streams()
        targets = {s.identity: s for s in target_playback(streams, self.config)}
        # Do not transfer a disappeared stream volume to a new stream.
        self.saved = {key: value for key, value in self.saved.items() if key in targets}
        causes = (False, False) if restoring else (linphone_active(streams, self.config), discord_active)
        active = any(causes) and not self.writes_suspended
        if causes != self.causes:
            log.info("Ducking activity: linphone=%s discord=%s ducking=%s",
                     *causes, active)
            self.causes = causes
        if self.writes_suspended:
            return
        if active:
            for key, stream in targets.items():
                original = self.saved.get(key, stream.volumes)
                desired = tuple(v * self.config.attenuation_factor for v in original)
                if len(original) != len(stream.volumes):
                    log.warning("Channel count changed for target id=%s", stream.index)
                    continue
                equal = all(isclose(v, target, abs_tol=1 / 65536)
                            for v, target in zip(stream.volumes, desired))
                try:
                    changed = equal or self._write(stream, desired)
                except BackendDisconnected:
                    # The server may have applied the write before the connection failed.
                    self.saved[key] = original
                    raise
                if changed:
                    if key not in self.saved:
                        log.info("Attenuated target id=%s, factor=%s",
                                 stream.index, self.config.attenuation_factor)
                    self.saved[key] = original
        else:
            for key, original in list(self.saved.items()):
                if len(original) != len(targets[key].volumes):
                    log.warning("Could not restore target identity=%s: channel count changed "
                                "(saved=%s, current=%s)", key, len(original),
                                len(targets[key].volumes))
                    continue
                if self._write(targets[key], original, restoring=True):
                    log.info("Restored target id=%s", targets[key].index)
                    del self.saved[key]
