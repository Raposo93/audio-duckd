"""Measure Discord sink inputs through the same libpulse session as introspection."""

import ctypes as C
from math import log10
from struct import iter_unpack
from time import monotonic

from .backend import BackendError

POLL_SECONDS = 0.05
PLAYBACK_SCAN_SECONDS = 0.5


class RecordStream:
    """Own one native recording stream and retain only window statistics."""

    RATE = 48000
    CHANNELS = 2
    FRAME_BYTES = CHANNELS * 2

    def __init__(self, pulse, bindings, native, index, source, frames):
        self.bindings = bindings
        self.native = native
        self.samples_per_window = frames * self.CHANNELS
        self.count = self.energy = 0
        self.opened = monotonic()
        pa = bindings.pa
        props = pa.proplist_from_string(
            "node.name=audio-duckd-discord node.dont-fallback=true "
            "node.dont-reconnect=true node.dont-move=true"
        )
        if not props:
            raise BackendError("Could not allocate recording properties")
        try:
            # PA_SAMPLE_S16LE = 3. Read explicit little-endian samples below.
            spec = bindings.PA_SAMPLE_SPEC(format=3, rate=self.RATE, channels=self.CHANNELS)
            self.handle = pa.stream_new_with_proplist(
                pulse._ctx, "audio-duckd-discord", C.byref(spec), None, props
            )
        finally:
            pa.proplist_free(props)
        if not self.handle:
            raise BackendError("Could not allocate recording stream")
        try:
            pa.stream_set_monitor_stream(self.handle, index)
            pa.stream_connect_record(
                self.handle, source.encode("utf-8"),
                bindings.PA_BUFFER_ATTR(fragsize=min(frames, self.RATE // 20) * self.FRAME_BYTES,
                                        maxlength=self.RATE * self.FRAME_BYTES),
                bindings.PA_STREAM_DONT_MOVE | bindings.PA_STREAM_ADJUST_LATENCY,
            )
        except pa.CallError:
            pa.stream_unref(self.handle)
            raise

    def read(self):
        state = self.native.pa_stream_get_state(self.handle)
        # PA_STREAM_READY = 2, PA_STREAM_FAILED = 3, PA_STREAM_TERMINATED = 4.
        if state != 2:
            if state in (3, 4) or monotonic() - self.opened >= 2.0:
                raise BackendError("Recording stream failed to open or was disconnected")
            return None

        latest = None
        # The requested server buffer is one second. Bound work even if ignored.
        consumed = 0
        while consumed < self.RATE * self.FRAME_BYTES:
            data, size = C.c_void_p(), C.c_size_t()
            if self.native.pa_stream_peek(self.handle, C.byref(data), C.byref(size)) < 0:
                raise BackendError("Could not read recording stream")
            if not size.value:
                break
            consumed += size.value
            try:
                if (not data or size.value % self.FRAME_BYTES
                        or consumed > self.RATE * self.FRAME_BYTES):
                    # A hole is missing audio, not measured silence.
                    self.count = self.energy = 0
                    latest = None
                    continue
                raw = (C.c_ubyte * size.value).from_address(data.value)
                for (sample,) in iter_unpack("<h", raw):
                    self.energy += sample * sample
                    self.count += 1
                    if self.count == self.samples_per_window:
                        power = self.energy / (self.count * 32768**2)
                        latest = 10 * log10(power) if power else float("-inf")
                        self.count = self.energy = 0
            finally:
                self.bindings.pa.stream_drop(self.handle)
        return latest

    def close(self):
        try:
            self.bindings.pa.stream_disconnect(self.handle)
        except self.bindings.pa.CallError:
            pass  # The server may already have removed the recording stream.
        finally:
            self.bindings.pa.stream_unref(self.handle)


class DiscordMonitor:
    """Reconcile recording streams by playback identity and current output."""

    def __init__(self, backend):
        # Keep pinned pulsectl internals and native signatures inside this adapter.
        from pulsectl import _pulsectl as bindings

        self.backend = backend
        self.pulse = backend.pulse
        self.bindings = bindings
        self.native = C.CDLL("libpulse.so.0")
        # pulsectl's peek binding uses int*, but libpulse writes a size_t.
        self.native.pa_stream_peek.argtypes = [
            C.POINTER(bindings.PA_STREAM), C.POINTER(C.c_void_p), C.POINTER(C.c_size_t),
        ]
        self.native.pa_stream_peek.restype = C.c_int
        self.native.pa_stream_get_state.argtypes = [C.POINTER(bindings.PA_STREAM)]
        self.native.pa_stream_get_state.restype = C.c_int
        numerator, denominator = backend.config.discord.sample_interval_seconds.as_integer_ratio()
        self.frames = max(1, (numerator * RecordStream.RATE + denominator // 2) // denominator)
        self.records = {}
        self.errors = {}
        self.scan_due = 0.0

    def _key(self, info):
        return self.backend._stream(info, "playback").identity, info.sink

    def _scan(self):
        self.backend._check_connected()
        try:
            candidates = [
                self._key(info) for info in self.pulse.sink_input_list()
                if info.proplist.get("application.process.binary", "").removesuffix(" (deleted)")
                in self.backend.config.applications.discord
            ]
        except self.backend.api.PulseError as exc:
            self.backend._raise_operation_error(exc)
        self.backend._check_connected()
        for key in self.records.keys() - set(candidates):
            self.records.pop(key).close()
        self.errors.clear()
        for key in candidates:
            if key in self.records:
                continue
            identity, sink = key
            try:
                source = self.pulse.sink_info(sink).monitor_source_name
                if not source or not source.endswith(".monitor"):
                    raise BackendError("Output has no named monitor source")
                # Resolve the current index again after looking up its output.
                if self._key(self.pulse.sink_input_info(identity[1])) != key:
                    raise BackendError("Playback identity or output changed before capture")
                self.backend._check_connected()
                self.records[key] = RecordStream(
                    self.pulse, self.bindings, self.native, identity[1], source, self.frames
                )
            except (BackendError, self.backend.api.PulseError, self.bindings.pa.CallError) as exc:
                self.backend._check_connected()
                self.errors[key] = str(exc)
        self.scan_due = monotonic() + PLAYBACK_SCAN_SECONDS

    def levels(self):
        if monotonic() >= self.scan_due:
            self._scan()
        try:
            self.pulse._pulse_iterate(block=False)
        except self.bindings.pa.CallError as exc:
            self.backend._raise_operation_error(exc)
        self.backend._check_connected()

        readings = []
        for key, record in list(self.records.items()):
            try:
                level = record.read()
            except (BackendError, self.bindings.pa.CallError) as exc:
                self.records.pop(key).close()
                self.errors[key] = str(exc)
                continue
            readings.append(self._reading(key, level))
        readings.extend(self._reading(key, None, error) for key, error in self.errors.items())
        measured = [reading["rms_dbfs"] for reading in readings if reading["status"] == "measured"]
        if measured:
            status, level = "measured", max(measured)
        elif any(reading["status"] == "silent" for reading in readings):
            status, level = "silent", None
        else:
            status, level = ("error" if self.errors else "no_samples"), None
        return {"status": status, "rms_dbfs": level, "streams": readings}

    @staticmethod
    def _reading(key, level, error=None):
        identity, sink = key
        silent = level == float("-inf")
        status = "silent" if silent else "no_samples" if level is None else "measured"
        reading = {
            "identity": identity, "sink": sink,
            "status": "error" if error is not None else status,
            "rms_dbfs": None if silent else level,
        }
        if error is not None:
            reading["error"] = error
        return reading

    def close(self):
        for record in self.records.values():
            record.close()
        self.records.clear()
        self.errors.clear()
