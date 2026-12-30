"""Offline policy and UI-navigation regression tests; never connect to a TV."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location("health", Path(__file__).with_name("airplay-health.py"))
health = importlib.util.module_from_spec(spec)
spec.loader.exec_module(health)

BASE = dict(enabled=True, booted=True, uptime=600, daemon=False, airplay_tcp=False,
            awake=True, home=True, idle_seconds=200, media_idle=True)
NOW = 100_000


class PolicyTests(unittest.TestCase):
    def test_healthy_resets_incident(self):
        state, result = health.evaluate(dict(misses=4, attempted=True), dict(BASE, daemon=True, airplay_tcp=True), NOW)
        self.assertEqual((state["misses"], state["attempted"], result), (0, False, "healthy"))

    def test_unavailable_port_does_not_trigger_ui(self):
        _, result = health.evaluate({}, dict(BASE, daemon=True), NOW)
        self.assertEqual(result, "daemon_present_tcp_unavailable")

    def test_two_distinct_failures_then_once(self):
        state, result = health.evaluate({}, BASE, NOW)
        self.assertEqual(result, "await_confirmation")
        _, result = health.evaluate(state, BASE, NOW + 1)
        self.assertEqual(result, "await_confirmation")
        state, result = health.evaluate(state, BASE, NOW + 900)
        self.assertEqual(result, "recover")
        self.assertTrue(state["attempted"])
        _, result = health.evaluate(state, BASE, NOW + 1800)
        self.assertEqual(result, "recovery_limited")

    def test_no_recovery_when_hdmi_playing_awake_or_recently_used(self):
        for changes in (dict(home=False), dict(media_idle=False), dict(awake=False),
                        dict(idle_seconds=20), dict(idle_seconds=None)):
            with self.subTest(changes=changes):
                state, _ = health.evaluate({}, BASE, NOW)
                state, result = health.evaluate(state, dict(BASE, **changes), NOW+900)
                self.assertEqual(result, "defer_until_idle_home")
                self.assertFalse(state.get("attempted", False))

    def test_feature_disabled_and_boot_grace(self):
        for changes in (dict(enabled=False), dict(booted=False), dict(uptime=50)):
            _, result = health.evaluate({}, dict(BASE, **changes), NOW)
            self.assertEqual(result, "disabled_or_starting")

    def test_gap_and_global_cooldown(self):
        state, _ = health.evaluate({}, BASE, NOW)
        state, result = health.evaluate(state, BASE, NOW+1800)
        self.assertEqual((state["misses"], result), (1, "await_confirmation"))
        state, result = health.evaluate(dict(state, last_attempt=NOW), BASE, NOW+2700)
        self.assertEqual(result, "recovery_limited")


class NavigationTests(unittest.TestCase):
    def test_verified_menu_path_and_return_home(self):
        tv = health.TV("fixture", "example:5555", "0"*64)
        tv.verify_identity = Mock()
        tv.shell = Mock()
        tv.focused = Mock(side_effect=[{"Search Your Settings"}, {health.DISPLAY}, {"Picture Settings"}, {health.AIRPLAY}])
        tv.press = Mock()
        tv.daemon = Mock(return_value=True)
        tv.recover()
        self.assertEqual([c.args for c in tv.press.call_args_list],
                         [("DOWN", "RIGHT", "RIGHT", "RIGHT", "RIGHT"), ("CENTER",),
                          ("DOWN", "DOWN", "DOWN"), ("CENTER",), ("HOME",)])

    def test_wrong_focus_never_confirms_wrong_menu(self):
        tv = health.TV("fixture", "example:5555", "0"*64)
        tv.verify_identity = Mock()
        tv.shell = Mock()
        tv.focused = Mock(side_effect=[{"Search Your Settings"}, {"Network"}])
        tv.press = Mock()
        with self.assertRaises(RuntimeError):
            tv.recover()
        self.assertNotIn(("CENTER",), [c.args for c in tv.press.call_args_list])
        self.assertEqual(tv.press.call_args_list[-1].args, ("HOME",))


if __name__ == "__main__":
    unittest.main()
