#!/usr/bin/env python3
"""Cut a 9:16 YouTube Short out of a finished 16:9 玉米講鬼 master.

usage: python3 -I make_short.py master.mp4 out.mp4 --segs "0-6.1,84.35-86.65,..." \
         --title "半夜坐錯車" --kicker "玉米親身經歷" --end1 "到底是誰叫的車？" --end2 "完整故事 ▶ 看長片" \
         [--end-audio music_stem.wav@176.7] [--crop-w 960] [--calm-edl edl.json] [--voice voice_stem.wav]
  --calm-edl: re-render each segment's picture from the EDL with CALM_FX=1 (no white flashes, no strobe flicker,
             no card flicker; audio still comes from the master) — Shorts must not strobe (user: "不要一直閃").
             Big centre cards are dropped over footage (only black-screen hooks keep them): "不要完全擋住畫面".
  --voice: the master's voice stem (STEMS_DIR voice.wav); segments are snapped to real silence so no line is cut off.

Layout (1080x1920): dark blurred copy of the frame's top 72 % (no ghost subtitles) fills the screen; the master is centre-cropped to crop-w x 1080
(keeps the burned-in subtitles and centred cards), scaled to 1080 wide and placed at y=470; title block on top
(y≈170-380); nothing important in the bottom 350 px (Shorts UI). Segments are joined with 40 ms audio fades so cuts
don't click; an end card (2.6 s) closes it, then the whole thing is loudness-normalised to -14 LUFS.
"""
import json, os, subprocess, sys, tempfile
import numpy as np
from PIL import Image
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "engine"))
import gfx  # noqa: E402

W, H = 1080, 1920


def arg(name, default=None):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default


def snap(segs, voice_wav, thr=-40.0, hold=0.15, max_end=0.8, max_start=0.4, words=None):
    """extend ends until the voice stays quiet for `hold` s, pull starts back to where the sound begins; merge overlaps.
    With `words` (faster-whisper word timestamps of the master's voice, [{"s","e","w"}]) a segment starts on its first
    word and ends after its last word, and never reaches into the neighbouring (skipped) sentence."""
    import wave
    w = wave.open(voice_wav); sr = w.getframerate()
    v = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768
    if w.getnchannels() > 1:
        v = v.reshape(-1, w.getnchannels()).mean(1)
    loud = lambda t: 20 * np.log10(np.sqrt((v[max(0, int(t * sr)):int((t + 0.02) * sr)] ** 2).mean()) + 1e-9) > thr
    out = []
    if words:
        lvl = lambda t: np.sqrt((v[max(0, int(t * sr)):int((t + 0.03) * sr)] ** 2).mean())
        def valley(lo, hi):  # quietest 30 ms between two words (or the start of a real pause)
            grid = np.arange(lo, max(hi, lo + 0.02), 0.01)
            for t in grid:
                if not any(loud(t + k * 0.01) for k in range(int(hold / 0.01))):
                    return t + 0.08
            return float(grid[int(np.argmin([lvl(t) for t in grid]))])
        for a, b in segs:
            ins = [i for i, w in enumerate(words) if a + 0.05 <= (w["s"] + w["e"]) / 2 <= b - 0.05]  # check the printed words; pull b in if a stray word from the next line sneaks in
            if not ins:
                out.append((a, b)); continue
            f, l = words[ins[0]], words[ins[-1]]
            pw = words[ins[0] - 1] if ins[0] > 0 else None
            nw = words[ins[-1] + 1] if ins[-1] + 1 < len(words) else None
            lo = valley(pw["e"] - 0.1, f["s"] + 0.08) - 0.08 if pw else max(0.0, f["s"] - 0.1)
            lo = max(lo, pw["s"] + 0.05) if pw else lo
            lo = max(lo, a - max_start)  # never reach far back (e.g. across a silent chapter card)
            hi = valley(l["e"] - 0.03, (nw["s"] + 0.12) if nw else l["e"] + max_end) if nw else l["e"] + 0.3
            if nw:
                hi = min(hi, nw["e"] - 0.05)
            if out and lo <= out[-1][1] + 0.05:
                out[-1] = (out[-1][0], round(max(out[-1][1], hi), 2))
            else:
                out.append((round(lo, 2), round(hi, 2)))
            print(f"  seg {a:7.2f}-{b:7.2f} -> {out[-1][0]:7.2f}-{out[-1][1]:7.2f}  [{''.join(words[i]['w'] for i in ins)}]")
        return out
    for a, b in segs:
        a2, b2 = a, b
        while a2 - 0.01 > max(0.0, a - max_start) and loud(a2 - 0.01):
            a2 -= 0.01
        while b2 < b + max_end and any(loud(b2 + k * 0.01) for k in range(int(hold / 0.01))):
            b2 += 0.01
        if b2 >= b + max_end - 1e-6:  # speech runs straight into the next line: cut at the quietest point instead
            grid = np.arange(b - 0.2, b + max_end, 0.01)
            lv = [np.sqrt((v[int(t * sr):int((t + 0.03) * sr)] ** 2).mean()) for t in grid]
            b2 = float(grid[int(np.argmin(lv))])
        else:
            b2 = min(b2 + 0.12, b + max_end)  # a breath of air after the last word
        if out and a2 <= out[-1][1] + 0.05:
            out[-1] = (out[-1][0], max(out[-1][1], b2))
        else:
            out.append((round(a2, 2), round(b2, 2)))
        print(f"  seg {a:7.2f}-{b:7.2f} -> {out[-1][0]:7.2f}-{out[-1][1]:7.2f}")
    return out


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
    req = list(segs)  # requested (subtitle-based) ranges: the PICTURE stays inside these
    if arg("--voice"):  # snap every segment to real silence so no sentence is cut off (user: "讓人把話說完")
        segs = snap(segs, arg("--voice"), words=json.load(open(arg("--words"))) if arg("--words") else None)
    def vis_range(a, b):  # picture window: the union of requested ranges this snapped segment covers, clipped to it
        cov = [(ra, rb) for ra, rb in req if rb > a and ra < b]
        if not cov:
            return a, b
        return max(a, min(r[0] for r in cov)), min(b, max(r[1] for r in cov))
    cw = int(arg("--crop-w", 960)); FY = int(arg("--fg-y", 380)); fh = round(1080 * W / cw / 2) * 2
    tmp = tempfile.mkdtemp()
    title = os.path.join(tmp, "title.png"); endc = os.path.join(tmp, "end.png")
    text_png([(arg("--kicker", ""), 44, (200, 196, 190), True), (arg("--title", ""), 120, (240, 238, 232), True)], title)
    text_png([(arg("--end1", ""), 92, (232, 34, 38), True), (arg("--end2", ""), 64, (240, 238, 232), False)], endc)
    # 1) cut + join segments (16:9), 40 ms audio fades at every joint
    parts = []
    eng = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "engine", "ghost.py")
    for i, (a, b) in enumerate(segs):
        p = os.path.join(tmp, f"s{i}.mp4"); d = b - a
        if arg("--calm-edl"):
            va, vb = vis_range(a, b)  # audio a..b (whole sentence), picture va..vb, edges held as still frames
            vv = os.path.join(tmp, f"v{i}.mp4")
            subprocess.run(["python3", "-I", eng, arg("--calm-edl"), vv, "--video-only", "--range", f"{va},{vb}"],
                           check=True, env=dict(os.environ, CALM_FX="1", SHORT_NO_CARDS="1", CARD_SCALE=str(round(min(1.0, cw / 1280), 2))), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            # trim stray picture changes in the first/last 0.4 s (title card, host flash, previous subtitle...)
            raw = subprocess.run(["ffmpeg", "-v", "error", "-i", vv, "-vf", "scale=96:54,format=gray", "-f", "rawvideo", "-"],
                                 capture_output=True).stdout
            fr_ = np.frombuffer(raw, np.uint8).reshape(-1, 54, 96).astype(np.float32)
            jumps = [k for k in range(1, len(fr_)) if np.abs(fr_[k] - fr_[k - 1]).mean() > 12]
            n_ = len(fr_); head = max([k for k in jumps if k <= 12], default=0); tail = min([k for k in jumps if k >= n_ - 12], default=n_)
            if head or tail < n_:
                trimmed = os.path.join(tmp, f"v{i}t.mp4")
                subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", vv, "-vf", f"trim=start_frame={head}:end_frame={tail},setpts=PTS-STARTPTS",
                                "-c:v", "libx264", "-preset", "fast", "-crf", "14", trimmed], check=True)
                print(f"    trimmed {head} head / {n_ - tail} tail frames", flush=True)
                vv = trimmed; va += head / 30; vb -= (n_ - tail) / 30
            pad = f"tpad=start_mode=clone:start_duration={va - a:.3f}:stop_mode=clone:stop_duration={b - vb + 0.1:.3f}"
            vin = ["-i", vv, "-ss", f"{a}", "-t", f"{d}", "-i", master, "-map", "0:v", "-map", "1:a", "-t", f"{d}", "-vf", pad]
        else:
            vin = ["-ss", f"{a}", "-i", master, "-t", f"{d}"]
        subprocess.run(["ffmpeg", "-v", "error", "-y"] + vin +
                       ["-af", f"afade=t=in:d=0.04,afade=t=out:st={max(0, d - 0.04)}:d=0.04",
                        "-c:v", "libx264", "-preset", "fast", "-crf", "14", "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", p], check=True)
        parts.append(p)
        print(f"  part {i}: {a:.2f}-{b:.2f} ({d:.1f}s)", flush=True)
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
          f"[b]crop={cw}:1080:(iw-{cw})/2:0,scale={W}:{fh}[fg];[bg][fg]overlay=0:{FY}[v1];"
          f"[v1][1:v]overlay=(W-w)/2:{FY}-h-20[v2];"
          f"[v2][2:v]overlay=(W-w)/2:{FY}+({fh}-h)/2:enable='gte(t,{t_end:.2f})'[v]")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", joined, "-i", title, "-i", endc, "-filter_complex", fc, "-map", "[v]",
                    "-map", "0:a", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-ar", "48000",
                    "-c:v", "libx264", "-preset", "slow", "-crf", "18", "-pix_fmt", "yuv420p", "-r", "30",
                    "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out], check=True)
    print(f"wrote {out}  ({dur:.1f}s)")


if __name__ == "__main__":
    main()
