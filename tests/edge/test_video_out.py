"""The AI picture's encoder settings: a viewer must get a full picture within ~1-2 s."""

from edge.ai_worker import video_out


def test_keyframe_every_second_so_switching_to_ai_starts_fast(monkeypatch):
    started = []
    monkeypatch.setattr(video_out.subprocess, "Popen", lambda cmd, stdin=None: started.append(cmd) or object())
    w = video_out.FfmpegWriter("rtmp://127.0.0.1/drone_ai", 1280, 720, fps=25)
    cmd = started[0]
    assert cmd[cmd.index("-g") + 1] == "25"
    assert cmd[cmd.index("-bf") + 1] == "0"
    assert w.cmd[-1] == "rtmp://127.0.0.1/drone_ai"
