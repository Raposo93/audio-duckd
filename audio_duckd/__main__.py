"""Manual entry point: python -m audio_duckd."""

import argparse
from dataclasses import asdict
import json
import logging
import os
import signal
import socket
from threading import Event
from time import monotonic

from .backend import BackendDisconnected, BackendError, PulseBackend
from .calibration import calibrate
from .detection import DiscordActivity
from .policy import DuckingPolicy
from .config import ConfigError, load_config
from .monitor import DiscordMonitor, POLL_SECONDS


def acquire_controller_lock():
    # Linux abstract sockets disappear when closed, even after a crash.
    lock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        lock.bind(f"\0audio-duckd-controller-{os.getuid()}")
    except OSError:
        lock.close()
        raise
    return lock


def main() -> int:
    parser = argparse.ArgumentParser(description="Attenuate target playback during Linphone or Discord activity")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--inspect", action="store_true", help="Print streams as JSON without modifying audio")
    modes.add_argument("--monitor-discord", action="store_true",
                       help="Print Discord playback levels and activity without changing volumes")
    modes.add_argument("--calibrate-discord", type=int, metavar="SECONDS",
                       help="Measure background and speech for SECONDS each (5 to 60)")
    parser.add_argument("--config", metavar="FILE", help="JSON configuration file")
    args = parser.parse_args()
    if args.calibrate_discord is not None and not 5 <= args.calibrate_discord <= 60:
        parser.error("--calibrate-discord requires 5 to 60 seconds per phase")
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        parser.error(str(exc))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    controller_lock = None
    if not (args.inspect or args.monitor_discord or args.calibrate_discord is not None):
        try:
            controller_lock = acquire_controller_lock()
        except OSError as exc:
            logging.error("Could not acquire the audio-duckd controller lock: %s", exc)
            return 1
    stopped = Event()
    previous_handlers = {}
    for signum in (signal.SIGINT, signal.SIGTERM):
        previous_handlers[signum] = signal.signal(signum, lambda *_: stopped.set())
    backend = None
    monitor = None
    policy = None
    result = 0
    writes_suspended = False
    try:
        if args.inspect:
            backend = PulseBackend(config)
            print(json.dumps([asdict(s) for s in backend.streams()], indent=2))
        elif args.calibrate_discord is not None:
            backend = PulseBackend(config)
            if not stopped.is_set():
                monitor = DiscordMonitor(backend)
                if not calibrate(monitor, stopped, args.calibrate_discord,
                                 config.discord.sample_interval_seconds):
                    logging.info("Discord calibration cancelled; no thresholds suggested")
        else:
            if args.monitor_discord:
                logging.info("audio-duckd started; measuring Discord playback")
            else:
                logging.info("audio-duckd started; watching Linphone and Discord")
            retry_delay = 0.5
            while not stopped.is_set():
                try:
                    if backend is None:
                        backend = PulseBackend(config)
                        if stopped.is_set():
                            break
                        monitor = DiscordMonitor(backend)
                        activity = DiscordActivity(config.discord)
                        next_refresh = 0.0
                        previous_discord = False
                        if not args.monitor_discord:
                            policy = DuckingPolicy(backend, config, writes_suspended=writes_suspended)
                        logging.info("Audio server connected; starting a new stream session")
                    if stopped.is_set():
                        break
                    levels = monitor.levels()
                    now = monotonic()
                    discord_active = activity.update(levels["streams"], now)
                    if args.monitor_discord:
                        levels["active"] = discord_active
                        print(json.dumps(levels, allow_nan=False), flush=True)
                    elif policy.ramping or now >= next_refresh or discord_active != previous_discord:
                        policy.refresh(discord_active=discord_active, now=now)
                        next_refresh = now + 0.5
                        previous_discord = discord_active
                except BackendDisconnected as exc:
                    if policy is not None and policy.saved:
                        writes_suspended = True
                        result = 1
                        logging.error(
                            "Volume writes suspended after disconnect; unrestored target "
                            "identities=%s; check target application volumes and restart the daemon",
                            list(policy.saved),
                        )
                    policy = None
                    if monitor is not None:
                        monitor.close()
                        monitor = None
                    if backend is not None:
                        try:
                            backend.close()
                        except (BackendError, OSError, RuntimeError) as close_exc:
                            logging.error("Could not close disconnected audio backend: %s", close_exc)
                            result = 1
                        backend = None
                    logging.warning("Audio server unavailable: %s; retrying in %s s", exc, retry_delay)
                    stopped.wait(retry_delay)
                    retry_delay = min(retry_delay * 2, 5.0)
                    continue
                retry_delay = 0.5
                stopped.wait(POLL_SECONDS)
    except (BackendError, ImportError, OSError, RuntimeError) as exc:
        logging.error("Could not run audio-duckd: %s", exc)
        result = 1
    finally:
        try:
            if policy is not None:
                try:
                    policy.refresh(restoring=True)
                except (BackendError, OSError, RuntimeError) as exc:
                    logging.error("Could not restore target volumes on exit: %s", exc)
                    result = 1
                if policy.saved:
                    logging.error(
                        "Unrestored target identities=%s; check target application volumes",
                        list(policy.saved),
                    )
                    result = 1
        finally:
            try:
                try:
                    if monitor is not None:
                        monitor.close()
                finally:
                    if backend is not None:
                        try:
                            backend.close()
                        except (BackendError, OSError, RuntimeError) as exc:
                            logging.error("Could not close audio backend on exit: %s", exc)
                            result = 1
            finally:
                try:
                    for signum, handler in previous_handlers.items():
                        signal.signal(signum, handler)
                finally:
                    if controller_lock is not None:
                        controller_lock.close()
    return result


if __name__ == "__main__":
    raise SystemExit(main())
