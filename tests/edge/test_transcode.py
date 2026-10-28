"""The H.265 -> H.264 converter mediamtx starts for an MK15 whose camera only sends H.265."""

import os

from edge import transcode
from edge.boot import configure

HERE = os.path.dirname(os.path.abspath(configure.__file__))


def test_gpu_server_converts_on_the_gpu_cpu_server_scales_down():
    gpu = transcode.command("drone_h265", "drone", has_gpu=True)
    assert gpu[gpu.index("-c:v") + 1] == "h264_nvenc"
    assert "rtsp://127.0.0.1:8554/drone_h265" in gpu and gpu[-1] == "rtsp://127.0.0.1:8554/drone"
    cpu = transcode.command("drone2_h265", "drone2", has_gpu=False, port=9554)
    assert cpu[cpu.index("-c:v") + 1] == "libx264" and "scale='min(1280,iw)':-2" in cpu
    assert cpu[-1] == "rtsp://127.0.0.1:9554/drone2"
    assert cpu[cpu.index("-bf") + 1] == "0" and cpu[cpu.index("-g") + 1] == "30"   # low delay, quick start


def test_only_plain_stream_names_are_accepted(capsys):
    assert transcode.main(["drone_h265"]) == 2
    assert transcode.main(["../etc", "drone"]) == 2
    assert transcode.main(["drone", "drone"]) == 2
    assert "usage" in capsys.readouterr().err


def test_mediamtx_starts_the_converter_for_h265_paths_with_the_release_code():
    tmpl = open(configure.TEMPLATE).read()
    assert '"~^(.+)_h265$":' in tmpl
    assert "runOnReady: /opt/agrocast/python -m edge.transcode $MTX_PATH $G1" in tmpl
    assert tmpl.index("_h265$") < tmpl.index("all_others:")          # matched before the catch-all
    unit = open(os.path.join(HERE, "systemd", "mediamtx.service")).read()
    assert "EnvironmentFile=-/etc/agrocast/release.env" in unit      # PYTHONPATH of the release
