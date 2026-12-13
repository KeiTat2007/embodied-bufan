"""把 record_sim.py 录的逐帧 PNG 合成 MP4（H.264，各帧时长和 GIF 一致）。

    python make_mp4.py <run 目录>

需要 imageio-ffmpeg（pip install imageio-ffmpeg，自带 ffmpeg 程序）。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import imageio_ffmpeg
from PIL import Image


def make_mp4(run_dir: Path) -> Path:
    frames = sorted((run_dir / "frames").glob("*.png"))
    gifs = sorted(run_dir.glob("sim_*.gif"))
    if not frames or not gifs:
        raise SystemExit(f"{run_dir} 里没有 frames/*.png 或 sim_*.gif")
    gif = gifs[0]
    durs = []
    with Image.open(gif) as im:
        for i in range(im.n_frames):
            im.seek(i)
            durs.append(im.info.get("duration", 700))
    if len(durs) != len(frames):
        raise SystemExit(f"帧数对不上：PNG {len(frames)}，GIF {len(durs)}")
    lst = run_dir / "frames_concat.txt"
    lines = []
    for p, ms in zip(frames, durs):
        lines += [f"file '{p.resolve().as_posix()}'", f"duration {ms / 1000:.3f}"]
    lines.append(f"file '{frames[-1].resolve().as_posix()}'")   # 末帧再写一次，它的 duration 才生效；总长再用 -t 截齐
    lst.write_text("\n".join(lines) + "\n", encoding="utf-8")
    out = gif.with_suffix(".mp4")
    cmd = [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
           "-t", f"{sum(durs) / 1000:.3f}",
           "-vf", "fps=30,format=yuv420p", "-c:v", "libx264", "-crf", "18", "-preset", "slow",
           "-movflags", "+faststart", str(out)]
    subprocess.run(cmd, check=True)
    lst.unlink()
    return out


if __name__ == "__main__":
    print(make_mp4(Path(sys.argv[1])))
