import unittest
from pathlib import Path
from unittest import mock

from backend.agent_stop import (
    clear_agent_parent_stopped,
    is_agent_parent_stopped,
    mark_agent_parent_stopped,
    should_watchdog_start_agent,
    stopped_flag_path,
)


class AgentParentStopTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = Path(self.id().replace(".", "_") + "_tmp")
        self._tmp.mkdir(exist_ok=True)
        self._flag = self._tmp / "gaming_timer_desktop_agent.stopped"
        self._patch = mock.patch("backend.agent_stop.stopped_flag_path", return_value=self._flag)
        self._patch.start()
        clear_agent_parent_stopped()

    def tearDown(self) -> None:
        clear_agent_parent_stopped()
        self._patch.stop()
        try:
            self._flag.unlink(missing_ok=True)
            self._tmp.rmdir()
        except OSError:
            pass

    def test_watchdog_starts_agent_when_not_parent_stopped(self):
        self.assertTrue(should_watchdog_start_agent(agent_running=False, parent_stopped=False))

    def test_watchdog_does_not_start_when_parent_stopped(self):
        self.assertFalse(should_watchdog_start_agent(agent_running=False, parent_stopped=True))

    def test_watchdog_does_not_start_when_already_running(self):
        self.assertFalse(should_watchdog_start_agent(agent_running=True, parent_stopped=False))

    def test_mark_and_clear_stopped_flag(self):
        self.assertFalse(is_agent_parent_stopped())
        path = mark_agent_parent_stopped()
        self.assertEqual(path, self._flag)
        self.assertTrue(is_agent_parent_stopped())
        clear_agent_parent_stopped()
        self.assertFalse(is_agent_parent_stopped())


if __name__ == "__main__":
    unittest.main()
