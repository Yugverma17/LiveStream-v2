"""An MK15's H.265 video turned into H.264 for browsers:  python -m edge.transcode <src> <dst>

Some cameras can only send H.265 (bard's ZR10 ignores the switch to H.264), and browsers
can't play H.265. The MK15 then publishes "<stream>_h265"; mediamtx starts this (runOnReady
in boot/mediamtx.yml.tmpl) as soon as that stream is live and stops it when it ends. It reads
the H.265 locally and writes H.264 into "<stream>", which the portal and the AI worker read
exactly as if the camera had sent H.264 itself.

GPU servers (AI plan) encode on the GPU (NVENC); others on the CPU, scaled to at most 1280
wide so a t3 keeps up in real time.
"""

import os
import re
import shutil
import subprocess
import sys

NAME = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
BITRATE = "3M"


def encoder_args(has_gpu):
    if has_gpu:
        return ["-c:v", "h264_nvenc", "-preset", "p2", "-b:v", BITRATE, "-maxrate", BITRATE, "-bufsize", "6M"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-tune", "zerolatency", "-b:v", BITRATE,
            "-maxrate", BITRATE, "-bufsize", "3M", "-vf", "scale='min(1280,iw)':-2"]


def command(src, dst, has_gpu, ffmpeg="ffmpeg", port=8554, encoder=None):
    return [ffmpeg, "-hide_banner", "-loglevel", "warning", "-fflags", "nobuffer",
            "-rtsp_transport", "tcp", "-i", f"rtsp://127.0.0.1:{port}/{src}", "-an",
            *(encoder or encoder_args(has_gpu)),
            "-g", "30", "-bf", "0", "-pix_fmt", "yuv420p",      # a keyframe a second, no B-frames: low delay
            "-f", "rtsp", "-rtsp_transport", "tcp", f"rtsp://127.0.0.1:{port}/{dst}"]


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2 or not all(NAME.fullmatch(a or "") for a in argv) or argv[0] == argv[1]:
        print("usage: python -m edge.transcode <stream>_h265 <stream>", file=sys.stderr)
        return 2
    encoder = os.environ.get("AGROCAST_TRANSCODE_ENCODER")          # tests: an encoder this build has
    cmd = command(argv[0], argv[1], shutil.which("nvidia-smi") is not None,
                  ffmpeg=os.environ.get("AGROCAST_FFMPEG", "ffmpeg"),
                  port=int(os.environ.get("RTSP_PORT", "8554")),
                  encoder=encoder.split() if encoder else None)
    print(f"[transcode] {argv[0]} -> {argv[1]} with {cmd[cmd.index('-c:v') + 1]}", flush=True)
    if os.name == "nt":                                            # (local tests on Windows)
        return subprocess.call(cmd)
    os.execvp(cmd[0], cmd)                                         # mediamtx stops ffmpeg itself


if __name__ == "__main__":
    sys.exit(main())
