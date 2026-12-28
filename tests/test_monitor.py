import ctypes as C
from struct import pack
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from audio_duckd.backend import BackendError, PulseBackend
from audio_duckd.config import Config
from audio_duckd.monitor import DiscordMonitor, RecordStream


def test_pcm_windows_distinguish_partial_data_holes_and_silence():
    blocks = iter([
        (pack("<hh", 16384, -16384), 4), (None, 0),
        (pack("<hh", -16384, 16384), 4), (None, 0),
        (None, 4), (None, 0),
        (bytes(8), 8), (None, 0),
    ])
    buffers = []

    def peek(handle, data, size):
        pcm, length = next(blocks)
        buffer = C.create_string_buffer(pcm) if pcm is not None else None
        buffers[:] = [buffer]
        data._obj.value = C.addressof(buffer) if buffer is not None else None
        size._obj.value = length
        return 0

    stream = RecordStream.__new__(RecordStream)
    stream.handle = object()
    stream.bindings = SimpleNamespace(pa=Mock())
    stream.native = SimpleNamespace(pa_stream_get_state=lambda _: 2, pa_stream_peek=peek)
    stream.samples_per_window = 4
    stream.count = stream.energy = 0

    assert stream.read() is None
    assert stream.read() == pytest.approx(-6.0206)
    assert stream.read() is None
    assert stream.read() == float("-inf")
    assert stream.bindings.pa.stream_drop.call_count == 4


def playback(index, binary="Discord", sink=3, client=7):
    return SimpleNamespace(
        index=index, client=client, sink=sink, mute=False, corked=False,
        proplist={"application.process.binary": binary, "application.process.id": "42"},
        volume=SimpleNamespace(values=[1.0, 1.0]),
    )


def fake_monitor():
    backend = PulseBackend.__new__(PulseBackend)
    backend.config = Config()
    backend.pulse = Mock(connected=True)
    backend.api = SimpleNamespace(PulseError=RuntimeError)
    monitor = DiscordMonitor.__new__(DiscordMonitor)
    monitor.backend, monitor.pulse = backend, backend.pulse
    monitor.bindings = SimpleNamespace(pa=SimpleNamespace(CallError=ValueError))
    monitor.native = None
    monitor.frames = 2400
    monitor.records, monitor.errors = {}, {}
    monitor.scan_due = 0.0
    monitor.pulse.sink_info.side_effect = lambda sink: SimpleNamespace(
        monitor_source_name=f"sink{sink}.monitor"
    )
    return monitor


def test_multiple_playback_streams_follow_move_reuse_and_disappearance():
    monitor = fake_monitor()
    first, second = Mock(), Mock()
    first.read.return_value = -20.0
    second.read.return_value = -12.0
    moved, replacement = Mock(), Mock()
    moved.read.return_value = float("-inf")
    replacement.read.return_value = None
    current = {1: playback(1), 2: playback(2), 3: playback(3, "brave")}
    monitor.pulse.sink_input_list.side_effect = lambda: list(current.values())
    monitor.pulse.sink_input_info.side_effect = current.__getitem__
    with patch("audio_duckd.monitor.RecordStream",
               side_effect=[first, second, moved, replacement]) as opened:
        level = monitor.levels()
        assert level["rms_dbfs"] == -12
        assert {item["identity"][1] for item in level["streams"]} == {1, 2}
        current.update({1: playback(1, sink=4), 2: playback(2, client=9)})
        monitor.scan_due = 0
        level = monitor.levels()
        assert level["status"] == "silent"
        assert {item["status"] for item in level["streams"]} == {"silent", "no_samples"}
        first.close.assert_called_once()
        second.close.assert_called_once()
        assert [call.args[3:5] for call in opened.call_args_list] == [
            (1, "sink3.monitor"), (2, "sink3.monitor"), (1, "sink4.monitor"),
            (2, "sink3.monitor"),
        ]
        del current[1]
        monitor.scan_due = 0
        assert monitor.levels()["status"] == "no_samples"
        moved.close.assert_called_once()
        monitor.close()
        replacement.close.assert_called_once()


def test_index_reuse_before_open_and_failed_open_are_reported_without_samples():
    monitor = fake_monitor()
    monitor.pulse.sink_input_list.return_value = [playback(1), playback(2)]
    monitor.pulse.sink_input_info.side_effect = [playback(1, "brave"), playback(2)]
    with patch("audio_duckd.monitor.RecordStream", side_effect=BackendError("open failed")) as opened:
        reading = monitor.levels()
    opened.assert_called_once()
    assert opened.call_args.args[3] == 2
    assert reading["status"] == "error"
    assert reading["rms_dbfs"] is None
    assert [s["status"] for s in reading["streams"]] == ["error", "error"]


def test_cli_monitor_recreates_capture_after_disconnect_and_never_uses_volume_policy(capsys):
    from audio_duckd.__main__ import main
    from audio_duckd.backend import BackendDisconnected

    first, second = Mock(), Mock()
    first.levels.side_effect = BackendDisconnected("session lost")
    second.levels.return_value = {"status": "silent", "rms_dbfs": None, "streams": []}
    old_activity, new_activity = Mock(), Mock()
    new_activity.update.return_value = False
    stopped = Mock()
    stopped.is_set.side_effect = [False, False, False, False, True]
    with patch("sys.argv", ["audio-duckd", "--monitor-discord"]), \
         patch("audio_duckd.__main__.PulseBackend") as backends, \
         patch("audio_duckd.__main__.DiscordMonitor", side_effect=[first, second]), \
         patch("audio_duckd.__main__.DiscordActivity",
               side_effect=[old_activity, new_activity]), \
         patch("audio_duckd.__main__.DuckingPolicy") as policy, \
         patch("audio_duckd.__main__.Event", return_value=stopped):
        assert main() == 0
    policy.assert_not_called()
    assert backends.call_count == 2
    first.close.assert_called_once()
    second.close.assert_called_once()
    old_activity.update.assert_not_called()
    new_activity.update.assert_called_once()
    assert '"active": false' in capsys.readouterr().out


@pytest.mark.parametrize("fails", [False, True])
def test_native_capture_selects_sink_input_before_connect_and_frees_failed_open(fails):
    pa = Mock()
    pa.CallError = ValueError
    if fails:
        pa.stream_connect_record.side_effect = ValueError("open failed")
    bindings = SimpleNamespace(
        pa=pa,
        PA_SAMPLE_SPEC=lambda **kw: C.c_int(),
        PA_BUFFER_ATTR=Mock(),
        PA_STREAM_DONT_MOVE=0x200,
        PA_STREAM_ADJUST_LATENCY=0x2000,
    )
    args = (SimpleNamespace(_ctx=object()), bindings, None, 42, "sink.monitor", 2400)
    if fails:
        with pytest.raises(ValueError, match="open failed"):
            RecordStream(*args)
        pa.stream_unref.assert_called_once_with(pa.stream_new_with_proplist.return_value)
    else:
        stream = RecordStream(*args)
        stream.close()
        pa.stream_disconnect.assert_called_once_with(stream.handle)
        pa.stream_unref.assert_called_once_with(stream.handle)
    methods = [call[0] for call in pa.method_calls]
    assert methods.index("stream_set_monitor_stream") < methods.index("stream_connect_record")
    assert pa.stream_set_monitor_stream.call_args.args[1] == 42
    assert pa.stream_connect_record.call_args.args[1] == b"sink.monitor"
    assert "node.dont-fallback=true" in pa.proplist_from_string.call_args.args[0]
