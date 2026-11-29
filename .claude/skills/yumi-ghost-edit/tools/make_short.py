#!/usr/bin/env python3
"""Cut a 9:16 YouTube Short out of a finished 16:9 玉米講鬼 master.

usage: python3 -I make_short.py master.mp4 out.mp4 --segs "0-6.1,84.35-86.65,..." \
         --title "半夜坐錯車" --kicker "玉米親身經歷" --end1 "到底是誰叫的車？" --end2 "完整故事 ▶ 看長片" \
         [--end-audio music_stem.wav@176.7] [--crop-w 1160]

Layout (1080x1920): dark blurred copy of the frame's top 72 % (no ghost subtitles) fills the screen; the master is centre-cropped to crop-w x 1080
(keeps the burned-in subtitles and centred cards), scaled to 1080 wide and placed at y=470; title block on top
(y≈170-380); nothing important in the bottom 350 px (Shorts UI). Segments are joined with 40 ms audio fades so cuts
don't click; an end card (2.6 s) closes it, then the whole thing is loudness-normalised to -14 LUFS.
"""
import os, subprocess, sys, tempfile
import numpy as np
from PIL import Image
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "engine"))
import gfx  # noqa: E402

W, H = 1080, 1920


def arg(name, default=None):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default


def text_png(lines, path, w=W, h=None):
    """lines: [(text, size, rgb, serif)] stacked and centred on a transparent canvas"""
    parts = []
    for text, size, rgb, serif in lines:
        m = gfx.text_mask(text, gfx.font(gfx.TC_SERIF if serif else gfx.TC_SANS, size), int(size * 0.06))
        parts.append(gfx.shadowed(gfx.solid(m, rgb), 10, (0, 6), 230))
    hh = h or sum(p.height for p in parts) + 30 * (len(parts) - 1)
    out = Image.new("RGBA", (w, hh), (0, 0, 0, 0)); y = (hh - sum(p.height for p in parts) - 30 * (len(parts) - 1)) // 2
    for p in parts:
        out.alpha_composite(p, ((w - p.width) // 2, y)); y += p.height + 30
    out.save(path)


def main():
    master, out = sys.argv[1], sys.argv[2]
    segs = [tuple(float(x) for x in s.split("-")) for s in arg("--segs").split(",")]
    cw = int(arg("--crop-w", 1160)); fh = round(1080 * W / cw / 2) * 2
    tmp = tempfile.mkdtemp()
    title = os.path.join(tmp, "title.png"); endc = os.path.join(tmp, "end.png")
    text_png([(arg("--kicker", ""), 44, (200, 196, 190), True), (arg("--title", ""), 120, (240, 238, 232), True)], title)
    text_png([(arg("--end1", ""), 92, (232, 34, 38), True), (arg("--end2", ""), 64, (240, 238, 232), False)], endc)
    # 1) cut + join segments (16:9), 40 ms audio fades at every joint
    parts = []
    for i, (a, b) in enumerate(segs):
        p = os.path.join(tmp, f"s{i}.mp4"); d = b - a
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{a}", "-i", master, "-t", f"{d}",
                        "-af", f"afade=t=in:d=0.04,afade=t=out:st={max(0, d - 0.04)}:d=0.04",
                        "-c:v", "libx264", "-preset", "fast", "-crf", "14", "-c:a", "pcm_s16le", p], check=True)
        parts.append(p)
    # end card: last frame of the final segment darkened, with a hit + optional music tail
    last = os.path.join(tmp, "last.png")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-sseof", "-0.1", "-i", parts[-1], "-frames:v", "1", last], check=True)
    ea = arg("--end-audio")
    endv = os.path.join(tmp, "endcard.mp4")
    ain = (["-ss", ea.split("@")[1], "-t", "2.6", "-i", ea.split("@")[0]] if ea else
           ["-f", "lavfi", "-t", "2.6", "-i", "anullsrc=r=48000:cl=mono"])
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-loop", "1", "-t", "2.6", "-i", last] + ain +
                   ["-vf", "boxblur=18:2,eq=brightness=-0.38,fps=30,format=yuv420p", "-af", "afade=t=out:st=1.6:d=1.0,aresample=48000",
                    "-ac", "2", "-c:v", "libx264", "-preset", "fast", "-crf", "14", "-c:a", "pcm_s16le", "-shortest", endv], check=True)
    lst = os.path.join(tmp, "list.txt")
    open(lst, "w").write("".join(f"file '{p}'\n" for p in parts + [endv]))
    joined = os.path.join(tmp, "joined.mkv")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-c:v", "libx264", "-preset", "fast",
                    "-crf", "14", "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", joined], check=True)
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", joined],
                               capture_output=True, text=True).stdout)
    t_end = dur - 2.6
    # 2) 9:16 compose + loudness
    fc = (f"[0:v]split[a][b];[a]crop=iw:ih*0.72:0:0,scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
          f"boxblur=40:3,eq=brightness=-0.42[bg];"
          f"[b]crop={cw}:1080:(iw-{cw})/2:0,scale={W}:{fh}[fg];[bg][fg]overlay=0:470[v1];"
          f"[v1][1:v]overlay=(W-w)/2:180[v2];"
          f"[v2][2:v]overlay=(W-w)/2:470+({fh}-h)/2:enable='gte(t,{t_end:.2f})'[v]")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", joined, "-i", title, "-i", endc, "-filter_complex", fc, "-map", "[v]",
                    "-map", "0:a", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-ar", "48000",
                    "-c:v", "libx264", "-preset", "slow", "-crf", "18", "-pix_fmt", "yuv420p", "-r", "30",
                    "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out], check=True)
    print(f"wrote {out}  ({dur:.1f}s)")


if __name__ == "__main__":
    main()
