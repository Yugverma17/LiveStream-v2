"""The comms thread's jobs, run one at a time against a fake API."""

from edge.ai_worker.comms import Comms
from edge.ai_worker.state import SharedState


class FakeApi:
    def __init__(self):
        self.calls = []
        self.config = None
        self.reset = False
        self.target = {}

    def set_follow_cmd(self, pan, tilt, active, track_id, state=None):
        self.calls.append(("follow", pan, tilt, active, track_id))
        return True

    def get_config(self):
        return self.config

    def take_reset_flag(self):
        return self.reset

    def get_follow_target(self):
        return self.target

    def get_gimbal_status(self):
        raise RuntimeError("API down")


def make():
    state, api = SharedState(), FakeApi()
    return state, api, Comms(api, state, 1920, 1080)


def test_found_target_sends_the_correction():
    state, api, comms = make()
    state.set_selection(7, 0)
    state.publish_frame([], {}, {}, correction={"pan": 12.0, "tilt": 0.0, "found": True, "ts": 1})
    comms._push_follow(1.0)
    assert api.calls == [("follow", 12.0, 0.0, True, 7)]


def test_switching_follow_off_stops_and_releases_the_target():
    state, api, comms = make()
    state.set_selection(7, 0)
    state.set_settings(follow_enabled=False)
    comms._push_follow(1.0)
    assert api.calls == [("follow", 0, 0, False, 7)]
    assert state.selection()[0] is None


def test_lost_target_holds_then_gives_up_after_3_5_s():
    state, api, comms = make()
    state.set_selection(7, 0)
    state.publish_frame([], {}, {}, correction={"pan": 0, "tilt": 0, "found": False, "ts": 1})
    comms._push_follow(10.0)
    comms._push_follow(13.0)
    assert api.calls[-1] == ("follow", 0, 0, True, 7)        # still holding
    comms._push_follow(13.6)
    assert api.calls[-1] == ("follow", 0, 0, False, 7)       # gave up
    assert state.selection()[0] is None


def test_settings_are_applied_and_a_reset_is_requested():
    state, api, comms = make()
    api.config = {"classes": {"0": "person", "19": "cow"}, "conf": 0.4, "model": "yolov8n.pt",
                  "overlay": False, "follow_speed": 30, "follow_enabled": True}
    api.reset = True
    comms._poll_settings()
    s = state.settings()
    assert (s.class_ids, s.conf, s.model, s.overlay, s.follow_speed) == ((0, 19), 0.4, "yolov8n.pt", False, 30.0)
    assert state.take_reset() is True


def test_unreachable_api_keeps_the_last_good_settings():
    state, api, comms = make()
    state.set_settings(conf=0.6)
    api.config = None
    comms._poll_settings()
    assert state.settings().conf == 0.6


def test_a_failing_job_does_not_break_the_others():
    state, api, comms = make()
    comms._guard("gimbal", comms._poll_gimbal)                # raises inside: swallowed
    api.target = {"track_id": 4, "class_id": 0}
    comms._guard("target", comms._poll_target)
    assert state.selection() == (4, 0)
