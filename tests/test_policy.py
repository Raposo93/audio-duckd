from dataclasses import replace
import unittest

import pytest

from audio_duckd.backend import BackendDisconnected, BackendError, Stream
from audio_duckd.policy import DuckingPolicy
from audio_duckd.config import Applications, Config


def stream(index, binary, volumes=(0.8, 0.6), **kwargs):
    return Stream(index, "playback", binary, index + 100, str(index), volumes, **kwargs)


class FakeBackend:
    def __init__(self, *streams):
        self.items = list(streams)
        self.writes = []
        self.fail = False

    def streams(self):
        return list(self.items)

    def set_volume(self, target, volumes):
        if self.fail:
            raise BackendError("simulated failure")
        self.writes.append((target.binary, target.index, volumes))
        self.items = [replace(s, volumes=volumes) if s.identity == target.identity else s
                      for s in self.items]


def instant_config(**kwargs):
    return Config(attenuation_ramp_seconds=0, restoration_ramp_seconds=0, **kwargs)


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.brave = stream(1, "brave")
        self.linphone = stream(2, "linphone", mute=True, corked=True)
        self.discord = stream(3, "Discord")
        self.backend = FakeBackend(self.brave, self.discord)
        self.policy = DuckingPolicy(self.backend, instant_config())

    def test_custom_selectors_and_multiple_targets(self):
        config = instant_config(applications=Applications(
            linphone=("phone",), discord=("chat",), targets=("music", "browser")),
            attenuation_factor=0.5)
        backend = FakeBackend(stream(1, "music"), stream(2, "browser"),
                              stream(3, "phone"), stream(4, "chat"), stream(5, "brave"))
        policy = DuckingPolicy(backend, config)
        policy.refresh()
        self.assertEqual(backend.writes, [("music", 1, (0.4, 0.3)),
                                          ("browser", 2, (0.4, 0.3))])
        policy.refresh(restoring=True)
        self.assertEqual(backend.items[0].volumes, (0.8, 0.6))

    def test_factor_limits_low_volume_and_no_compounding(self):
        for factor in (0, 0.2, 1):
            with self.subTest(factor=factor):
                backend = FakeBackend(stream(1, "brave", (0.1, 0.05)), self.linphone)
                policy = DuckingPolicy(backend, instant_config(attenuation_factor=factor))
                policy.refresh()
                policy.refresh()
                self.assertEqual(backend.items[0].volumes, (0.1 * factor, 0.05 * factor))
                policy.refresh(restoring=True)
                self.assertEqual(backend.items[0].volumes, (0.1, 0.05))

    def test_channel_count_change_does_not_apply_a_partial_comparison(self):
        self.backend.items.append(self.linphone)
        self.policy.refresh()
        self.backend.items[0] = replace(self.backend.items[0], volumes=(0.8 * 0.2,))
        self.policy.refresh()
        self.assertEqual(len(self.backend.writes), 1)
        self.assertEqual(self.policy.saved[self.brave.identity], self.brave.volumes)

    def test_enter_hold_and_leave_activity_restores_each_channel(self):
        self.policy.refresh()
        self.assertEqual(self.backend.writes, [])
        self.backend.items.append(self.linphone)
        self.policy.refresh()
        self.policy.refresh()
        self.assertEqual(self.backend.writes, [("brave", 1, (0.8 * 0.2, 0.6 * 0.2))])
        self.backend.items = [s for s in self.backend.items if s.binary != "linphone"]
        self.policy.refresh()
        self.assertEqual(self.backend.writes[-1], ("brave", 1, (0.8, 0.6)))
        self.assertEqual(self.policy.saved, {})

    def test_channel_count_change_blocks_restore_until_original_layout_returns(self):
        for restoring in (False, True):
            with self.subTest(restoring=restoring):
                backend = FakeBackend(self.brave, self.linphone)
                policy = DuckingPolicy(backend, instant_config())
                policy.refresh()
                backend.items = [replace(self.brave, volumes=(0.1,))]
                policy.refresh(restoring=restoring)
                self.assertEqual(len(backend.writes), 1)
                self.assertEqual(backend.items[0].volumes, (0.1,))
                backend.items[0] = replace(self.brave, volumes=(0.1, 0.1))
                policy.refresh(restoring=restoring)
                self.assertEqual(backend.items[0].volumes, self.brave.volumes)
                self.assertEqual(policy.saved, {})

    def test_each_surviving_stream_restores_independently_and_keeps_current_mute(self):
        first = replace(self.brave, mute=True)
        second = stream(4, "brave", (0.1, 0.05))
        vanished = stream(5, "brave", (0.3,))
        backend = FakeBackend(first, second, vanished, self.linphone)
        policy = DuckingPolicy(backend, instant_config())
        policy.refresh()
        self.assertEqual([s.volumes for s in backend.items[:3]],
                         [(0.8 * 0.2, 0.6 * 0.2), (0.1 * 0.2, 0.05 * 0.2), (0.3 * 0.2,)])
        self.assertTrue(backend.items[0].mute)
        self.assertFalse(backend.items[1].mute)
        # Manual mute changes must survive restoration too.
        backend.items = [replace(backend.items[0], mute=False),
                         replace(backend.items[1], mute=True)]
        policy.refresh()
        self.assertEqual(backend.writes[-2:], [("brave", 1, first.volumes),
                                               ("brave", 4, second.volumes)])
        self.assertFalse(backend.items[0].mute)
        self.assertTrue(backend.items[1].mute)
        self.assertEqual(policy.saved, {})

    def test_silence_and_microphone_mute_do_not_end_activity(self):
        capture = replace(self.linphone, direction="capture")
        self.backend.items.append(capture)
        self.policy.refresh()
        self.backend.items[-1] = replace(capture, mute=False, corked=False)
        self.policy.refresh()
        self.backend.items[-1] = replace(capture, mute=True, corked=True)
        self.policy.refresh()
        self.assertEqual(self.backend.writes, [("brave", 1, (0.8 * 0.2, 0.6 * 0.2))])
        self.assertTrue(self.policy.saved)

    def test_discord_and_linphone_are_never_written(self):
        self.backend.items.extend([self.linphone, replace(self.brave, direction="capture")])
        self.policy.refresh()
        self.policy.refresh(restoring=True)
        self.assertTrue(all(binary == "brave" for binary, _, _ in self.backend.writes))
        self.assertEqual(self.backend.items[1], self.discord)
        self.assertEqual(self.backend.items[2], self.linphone)
        self.assertEqual(self.backend.items[3], replace(self.brave, direction="capture"))

    def test_new_brave_stream_during_call_has_its_own_original_volume(self):
        self.backend.items.append(self.linphone)
        self.policy.refresh()
        self.backend.items.append(stream(4, "brave", (0.4,)))
        self.policy.refresh()
        self.policy.refresh(restoring=True)
        self.assertIn(("brave", 1, (0.8, 0.6)), self.backend.writes)
        self.assertIn(("brave", 4, (0.4,)), self.backend.writes)

    def test_manual_changes_are_ducked_again_without_losing_original(self):
        self.backend.items.append(self.linphone)
        self.policy.refresh()
        self.backend.items[0] = replace(self.brave, volumes=(0.9, 0.9))
        self.policy.refresh()
        self.assertEqual(self.backend.writes[-1], ("brave", 1, (0.8 * 0.2, 0.6 * 0.2)))
        self.policy.refresh(restoring=True)
        self.assertEqual(self.backend.writes[-1], ("brave", 1, (0.8, 0.6)))

    def test_disappeared_stream_does_not_transfer_volume_to_replacement(self):
        self.backend.items.append(self.linphone)
        self.policy.refresh()
        self.backend.items = [stream(9, "brave", (0.3, 0.3))]
        self.policy.refresh()
        self.assertEqual(len(self.backend.writes), 1)
        self.assertEqual(self.policy.saved, {})

    def test_reused_index_does_not_restore_discord(self):
        self.backend.items.append(self.linphone)
        self.policy.refresh()
        self.backend.items = [stream(1, "Discord")]
        self.policy.refresh()
        self.assertEqual(len(self.backend.writes), 1)

    def test_reused_index_for_new_brave_client_gets_new_original(self):
        self.backend.items.append(self.linphone)
        self.policy.refresh()
        self.backend.items[0] = replace(self.brave, client=500, volumes=(0.3, 0.4))
        self.policy.refresh()
        self.policy.refresh(restoring=True)
        self.assertEqual(self.backend.writes[-1], ("brave", 1, (0.3, 0.4)))

    def test_failed_duck_is_retried_without_saving_unmodified_stream(self):
        self.backend.items.append(self.linphone)
        self.backend.fail = True
        self.policy.refresh()
        self.assertEqual(self.policy.saved, {})
        self.backend.fail = False
        self.policy.refresh()
        self.assertEqual(self.backend.writes[-1], ("brave", 1, (0.8 * 0.2, 0.6 * 0.2)))

    def test_failed_restore_is_retried(self):
        self.backend.items.append(self.linphone)
        self.policy.refresh()
        self.backend.items = self.backend.items[:2]
        self.backend.fail = True
        self.policy.refresh()
        self.assertTrue(self.policy.saved)
        self.backend.fail = False
        self.policy.refresh()
        self.assertEqual(self.backend.writes[-1], ("brave", 1, (0.8, 0.6)))
        self.assertEqual(self.policy.saved, {})

    def test_disconnect_during_write_keeps_original_and_stops_other_writes(self):
        self.backend.items.extend([self.linphone, stream(4, "brave")])

        def disconnect(target, volumes):
            raise BackendDisconnected("write acknowledgement lost")

        self.backend.set_volume = disconnect
        with self.assertRaises(BackendDisconnected):
            self.policy.refresh()
        self.assertEqual(self.policy.saved, {self.brave.identity: self.brave.volumes})

    def test_shutdown_restore_is_independent_retryable_and_idempotent(self):
        second = stream(4, "brave", (0.1, 0.05))
        vanished = stream(5, "brave", (0.3,))
        backend = FakeBackend(self.brave, second, vanished, self.linphone)
        policy = DuckingPolicy(backend, instant_config())
        policy.refresh()
        write = backend.set_volume

        def fail_first(target, volumes):
            if target.identity == self.brave.identity:
                raise BackendError("stream disappeared before write")
            write(target, volumes)

        # One stream disappears after enumeration; another before enumeration.
        backend.items = [s for s in backend.items if s.identity != vanished.identity]
        backend.set_volume = fail_first
        policy.refresh(restoring=True)
        self.assertEqual(policy.saved, {self.brave.identity: self.brave.volumes})
        self.assertEqual(backend.writes[-1], ("brave", 4, second.volumes))
        backend.set_volume = write
        policy.refresh(restoring=True)
        writes = list(backend.writes)
        policy.refresh(restoring=True)
        self.assertEqual(backend.writes, writes)
        self.assertEqual(backend.items[0].volumes, self.brave.volumes)
        self.assertEqual(policy.saved, {})

    def test_multiple_linphone_streams_require_last_stream_to_disappear(self):
        self.backend.items.extend([self.linphone, replace(self.linphone, index=8)])
        self.policy.refresh()
        self.backend.items.pop()
        self.policy.refresh()
        self.assertEqual(len(self.backend.writes), 1)
        self.backend.items.pop()
        self.policy.refresh()
        self.assertEqual(self.backend.writes[-1], ("brave", 1, (0.8, 0.6)))


if __name__ == "__main__":
    unittest.main()


@pytest.mark.parametrize("first,ending", [
    ("linphone", "linphone"), ("linphone", "discord"),
    ("discord", "linphone"), ("discord", "discord"),
])
def test_combined_causes_use_one_attenuation_and_restore_after_last(first, ending, caplog):
    brave = stream(1, "brave", (0.8, 0.6))
    phone = replace(stream(2, "linphone"), direction="capture", mute=True, corked=True)
    discord = stream(3, "Discord")
    backend = FakeBackend(brave, discord)
    policy = DuckingPolicy(backend, instant_config())
    caplog.set_level("INFO", logger="audio_duckd.policy")

    def refresh(linphone, discord_active):
        targets = [s for s in backend.items if s.binary != "linphone"]
        backend.items = [*targets, phone] if linphone else targets
        for _ in range(3):
            policy.refresh(discord_active=discord_active)

    refresh(False, False)
    assert backend.writes == []
    refresh(first == "linphone", first == "discord")
    refresh(True, True)
    refresh(ending != "linphone", ending != "discord")
    assert backend.writes == [("brave", 1, (0.8 * 0.2, 0.6 * 0.2))]
    refresh(False, False)
    assert backend.writes[-1] == ("brave", 1, brave.volumes)
    assert len(backend.writes) == 2
    assert sum("Ducking activity:" in record.message for record in caplog.records) == 4
    assert sum("ducking=True" in record.message for record in caplog.records) == 3


def test_ramps_reverse_from_last_applied_factor_and_keep_original_channels():
    brave = stream(1, "brave", (0.8, 0.6), mute=True)
    phone, discord = stream(2, "linphone"), stream(3, "Discord")
    backend = FakeBackend(brave, phone, discord)
    policy = DuckingPolicy(backend)

    def verify(now, factor, *, discord_active=False):
        policy.refresh(now=now, discord_active=discord_active)
        assert backend.items[0].volumes == pytest.approx(tuple(v * factor for v in brave.volumes))
        assert backend.items[0].mute

    verify(0, 1)
    assert backend.writes == []
    verify(0.05, 0.8, discord_active=True)
    backend.items.pop(1)
    verify(0.10, 0.6, discord_active=True)
    before_reverse = list(backend.writes)
    verify(0.15, 0.6)
    assert backend.writes == before_reverse
    verify(0.25, 0.68)
    verify(0.30, 0.68, discord_active=True)
    verify(0.40, 0.44, discord_active=True)
    verify(0.51, 0.2, discord_active=True)
    writes = len(backend.writes)
    verify(0.55, 0.2, discord_active=True)
    assert len(backend.writes) == writes
    verify(0.60, 0.2)
    verify(0.85, 0.6)
    verify(1.11, 1)
    assert backend.items[0].volumes == brave.volumes
    assert policy.saved == {}
    assert backend.items[1] == discord
    assert all(binary == "brave" for binary, _, _ in backend.writes)


def test_ramps_follow_independent_streams_and_index_reuse():
    brave = stream(1, "brave")
    backend = FakeBackend(brave)
    policy = DuckingPolicy(backend)
    policy.refresh(discord_active=True, now=0)
    policy.refresh(discord_active=True, now=0.1)
    new = stream(4, "brave", (0.3,))
    backend.items.append(new)
    policy.refresh(discord_active=True, now=0.15)
    assert backend.items[1] == new
    policy.refresh(discord_active=True, now=0.2)
    assert backend.items[0].volumes == tuple(v * 0.2 for v in brave.volumes)
    assert backend.items[1].volumes == pytest.approx((0.24,))

    replacement = replace(brave, client=500, volumes=(0.45, 0.25))
    backend.items[0] = replacement
    policy.refresh(now=0.25)
    del backend.items[1]
    policy.refresh(now=0.3)
    policy.refresh(now=1)
    assert backend.items == [replacement]
    assert policy.saved == {}


@pytest.mark.parametrize("attenuation,restoration", [(0, 0.5), (0.2, 0)])
def test_zero_duration_applies_only_to_the_configured_direction(attenuation, restoration):
    brave = stream(1, "brave")
    backend = FakeBackend(brave)
    policy = DuckingPolicy(backend, Config(attenuation_ramp_seconds=attenuation,
                                         restoration_ramp_seconds=restoration))
    ducked = tuple(v * 0.2 for v in brave.volumes)
    policy.refresh(now=0, discord_active=True)
    assert backend.items[0].volumes == (brave.volumes if attenuation else ducked)
    policy.refresh(now=0.3, discord_active=True)
    assert backend.items[0].volumes == ducked
    policy.refresh(now=0.4)
    assert backend.items[0].volumes == (ducked if restoration else brave.volumes)
    policy.refresh(now=0.95)
    assert backend.items[0].volumes == brave.volumes


def test_shutdown_bypasses_a_partly_completed_restoration():
    brave = stream(1, "brave")
    backend = FakeBackend(brave)
    policy = DuckingPolicy(backend)
    policy.refresh(discord_active=True, now=0)
    policy.refresh(discord_active=True, now=0.2)
    policy.refresh(now=0.3)
    policy.refresh(now=0.4)
    assert backend.items[0].volumes == pytest.approx((0.288, 0.216))
    policy.refresh(restoring=True, now=0.41)
    assert backend.items[0].volumes == brave.volumes
    assert policy.saved == {}


@pytest.mark.parametrize("mode,amount,original,expected", [
    ("proportional", 0.2, (0.8, 0.4), (0.16, 0.08)),
    ("proportional", 0.2, (0.1,), (0.02,)),
    ("fixed", 0.2, (0.8, 0.4), (0.2, 0.1)),
    ("fixed", 0.2, (0.5,), (0.2,)),
    ("fixed", 0.2, (0.1, 0.05), (0.1, 0.05)),
    ("fixed", 0.2, (0.2, 0.1), (0.2, 0.1)),
    ("fixed", 0.2, (0.0, 0.0), (0.0, 0.0)),
    ("fixed", 0.0, (0.5, 0.25), (0.0, 0.0)),
    ("fixed", 0.0, (0.0, 0.0), (0.0, 0.0)),
    ("fixed", 1.0, (0.8, 0.4), (0.8, 0.4)),
    ("fixed", 1.0, (1.25, 0.625), (1.0, 0.5)),
    ("fixed", 0.2, (1.5, 0.75), (0.2, 0.1)),
])
def test_attenuation_modes_preserve_balance_and_restore_exactly(mode, amount, original, expected):
    brave = stream(1, "brave", original, mute=True)
    backend = FakeBackend(brave)
    policy = DuckingPolicy(backend, instant_config(attenuation_mode=mode, attenuation_factor=amount))
    policy.refresh(discord_active=True)
    policy.refresh(discord_active=True)
    assert backend.items[0].volumes == pytest.approx(expected)
    assert backend.items[0].mute
    assert len(backend.writes) == (0 if original == expected else 1)
    policy.refresh()
    assert backend.items[0] == brave


def test_fixed_ramps_use_originals_across_cause_changes_and_new_targets():
    brave = stream(1, "brave", (0.8, 0.4))
    phone = replace(stream(2, "linphone"), direction="capture", mute=True, corked=True)
    discord = stream(3, "Discord")
    backend = FakeBackend(brave, phone, discord)
    policy = DuckingPolicy(backend, Config(attenuation_mode="fixed"))

    policy.refresh(now=0)
    policy.refresh(now=0.1, discord_active=True)
    assert backend.items[0].volumes == pytest.approx((0.5, 0.25))
    backend.items.remove(phone)
    new = stream(4, "brave", (0.5, 0.25))
    backend.items.append(new)
    policy.refresh(now=0.2, discord_active=True)
    assert backend.items[0].volumes == pytest.approx((0.2, 0.1))
    assert backend.items[-1] == new
    policy.refresh(now=0.41, discord_active=True)
    assert backend.items[-1].volumes == pytest.approx((0.2, 0.1))

    policy.refresh(now=0.5)
    policy.refresh(now=0.75)
    assert backend.items[0].volumes == pytest.approx((0.5, 0.25))
    assert backend.items[-1].volumes == pytest.approx((0.35, 0.175))
    before = list(backend.items)
    policy.refresh(now=0.8, discord_active=True)
    assert backend.items == before
    policy.refresh(now=1.01, discord_active=True)
    assert backend.items[0].volumes == pytest.approx((0.2, 0.1))
    assert backend.items[-1].volumes == pytest.approx((0.2, 0.1))
    policy.refresh(now=1.02, restoring=True)
    assert backend.items == [brave, discord, new]
    assert all(binary == "brave" for binary, _, _ in backend.writes)
