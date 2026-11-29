#!/usr/bin/python3
"""CutZone - editor video lokal untuk Ubuntu (GTK3 + ffmpeg)."""
import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Gst", "1.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, GObject, Gst, Gtk, GLib

from paths import (FF, FP, FONT, FONTS, PROJECT_FILE, SHORTCUT_FILE,
                   TEMPLATE_DIR, THUMB_DIR, DATA_DIR, RECENT_FILE, QUEUE_FILE)

W, H, FPS = 1280, 720, 30
COLOR_FILTERS = {
    "Asli": "",
    "Cerah": "eq=brightness=0.06:contrast=1.12:saturation=1.10",
    "Hitam putih": "hue=s=0",
    "Vintage": "eq=contrast=0.90:saturation=0.70:brightness=0.03",
    "Dingin": "eq=contrast=1.05:saturation=0.85:brightness=-0.02",
    "Hangat": "eq=contrast=1.05:saturation=1.20:brightness=0.02",
}
TRANSITIONS = ("fade", "wipeleft", "wiperight", "slideleft", "slideright")
CURVES = ("Tidak ada", "Midtones", "Shadows", "Highlights")


def clip_duration(c):
    speed = max(0.05, float(c.get("speed", 1)))
    return max(0.05, (float(c["end"]) - float(c["start"])) / speed)


def tempo_chain(speed):
    parts, v = [], float(speed)
    while v < 0.5:
        parts.append(0.5)
        v /= 0.5
    while v > 2.0:
        parts.append(2.0)
        v /= 2.0
    parts.append(v)
    return ",".join(f"atempo={x:.4f}" for x in parts)


def probe(path):
    out = subprocess.check_output(
        [FP, "-v", "error", "-show_entries",
         "format=duration:stream=codec_type", "-of", "json", path], text=True)
    data = json.loads(out)
    return {
        "duration": float(data.get("format", {}).get("duration", 0) or 0),
        "has_audio": any(s.get("codec_type") == "audio"
                         for s in data.get("streams", [])),
    }


def esc(text):
    for a, b in (("\\", "\\\\"), ("'", "\\'"), (":", "\\:"), (",", "\\,")):
        text = text.replace(a, b)
    return text


def esc_path(path):
    """Path untuk filtergraph: slash maju + escape drive colon dua backslash."""
    return path.replace("\\", "/").replace(":", "\\\\:")


C = "\\,"


def interp_expr(keyframes, field, default, var="t", ease=None):
    """Linear keyframe interpolation as an ffmpeg timeline expression."""
    pts = sorted((float(k["t"]), float(k.get(field, default)))
                 for k in keyframes)
    if not pts:
        return f"{float(default):.4f}"
    if len(pts) == 1:
        return f"{pts[0][1]:.4f}"
    expr = f"{pts[-1][1]:.4f}"
    for i in range(len(pts) - 2, -1, -1):
        t0, v0 = pts[i]
        t1, v1 = pts[i + 1]
        span = max(0.001, t1 - t0)
        u = f"({var}-{t0:.4f})/{span:.4f}"
        if ease == "Smooth":
            u = f"({u}*{u}*(3-2*{u}))"
        elif ease == "Elastic":
            u = f"sin({u}*1.5708)"
        expr = (f"if(lt({var}{C}{t1:.4f}){C}"
                f"({v0:.4f}+({v1 - v0:.4f})*{u}){C}{expr})")
    return f"if(lt({var}{C}{pts[0][0]:.4f}){C}{pts[0][1]:.4f}{C}{expr})"


def remove_background_image(path):
    from rembg import remove
    folder = THUMB_DIR
    os.makedirs(folder, exist_ok=True)
    dest = os.path.join(folder, "nobg_" +
                        hashlib.md5(path.encode()).hexdigest()[:12] + ".png")
    with open(path, "rb") as fh:
        result = remove(fh.read())
    with open(dest, "wb") as fh:
        fh.write(result)
    return dest


def track_point_video(path, x, y, start, end):
    """Lacak satu titik dengan optical flow; hasil jadi keyframe."""
    import cv2
    import numpy as np
    cap = cv2.VideoCapture(path)
    cap.set(cv2.CAP_PROP_POS_MSEC, start * 1000)
    ok, frame = cap.read()
    if not ok:
        cap.release()
        return []
    point = np.float32([[x, y]]).reshape(-1, 1, 2)
    old = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    out, t = [], start
    while t <= end:
        ok, frame = cap.read()
        if not ok:
            break
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        moved, status, _ = cv2.calcOpticalFlowPyrLK(old, gray, point, None)
        if moved is not None and status[0][0] == 1:
            point = moved.reshape(-1, 1, 2)
        out.append({"t": round(t, 2), "x": float(point[0][0][0]),
                    "y": float(point[0][0][1]), "scale": 1, "opacity": 1})
        old, t = gray, t + 0.5
    cap.release()
    return out


def remove_background_video(path, out, max_frames=90):
    """Hapus latar video frame-per-frame dengan rembg → WebM alpha."""
    import cv2
    import numpy as np
    from rembg import remove, new_session
    cap = cv2.VideoCapture(path)
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)) or 320
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) or 180
    fps = cap.get(cv2.CAP_PROP_FPS) or 25
    cap.release()
    src = subprocess.Popen([FF, "-v", "error", "-i", path,
                            "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                           stdout=subprocess.PIPE)
    dst = subprocess.Popen(
        [FF, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgba",
         "-s", f"{w}x{h}", "-r", str(fps), "-i", "-", "-c:v", "libvpx",
         "-pix_fmt", "yuva420p", "-auto-alt-ref", "0", out],
        stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    session = new_session("u2net")
    count = 0
    try:
        while count < max_frames:
            raw = src.stdout.read(w * h * 3)
            if len(raw) != w * h * 3:
                break
            frame = np.frombuffer(raw, np.uint8).reshape(h, w, 3)
            okbuf, buf = cv2.imencode(
                ".png", cv2.cvtColor(frame, cv2.COLOR_RGB2BGR))
            if not okbuf:
                break
            png = remove(buf.tobytes(), session=session)
            rgba = cv2.imdecode(np.frombuffer(png, np.uint8),
                                cv2.IMREAD_UNCHANGED)
            if rgba is None:
                rgba = cv2.cvtColor(frame, cv2.COLOR_RGB2BGRA)
            if rgba.shape[:2] != (h, w):
                rgba = cv2.resize(rgba, (w, h))
            if rgba.shape[2] == 3:
                rgba = cv2.cvtColor(rgba, cv2.COLOR_BGR2BGRA)
            try:
                dst.stdin.write(cv2.cvtColor(rgba, cv2.COLOR_BGRA2RGBA).tobytes())
            except BrokenPipeError:
                raise RuntimeError(dst.stderr.read().decode()[-500:])
            count += 1
    finally:
        src.stdout.close()
        dst.stdin.close()
        src.wait()
        dst.wait()
    return out, count


def track_objects_video(path, start, bboxes):
    return [track_object_video(path, start, b) for b in bboxes]


def track_object_video(path, start, bbox):
    """Lacak satu objek (bbox x,y,w,h) dengan TrackerMIL → keyframe."""
    import cv2
    cap = cv2.VideoCapture(path)
    cap.set(cv2.CAP_PROP_POS_MSEC, start * 1000)
    ok, frame = cap.read()
    if not ok:
        cap.release()
        return []
    tracker = cv2.TrackerMIL_create()
    try:
        tracker.init(frame, tuple(int(v) for v in bbox))
    except Exception:
        cap.release()
        return []
    out, t = [], start
    while t <= start + 10:
        ok, frame = cap.read()
        if not ok:
            break
        success, box = tracker.update(frame)
        if success:
            x, y, bw, bh = box
            out.append({"t": round(t, 2), "x": float(x + bw / 2),
                        "y": float(y + bh / 2), "scale": 1, "opacity": 1})
        t += 0.5
    cap.release()
    return out


def make_scopes(video, td):
    frame = os.path.join(td, "frame.png")
    subprocess.run([FF, "-y", "-v", "error", "-ss", "1", "-i", video,
                    "-frames:v", "1", frame], capture_output=True)
    out = []
    for name, filt in (("waveform", "waveform"),
                       ("vectorscope", "vectorscope")):
        dest = os.path.join(td, name + ".png")
        subprocess.run([FF, "-y", "-v", "error", "-i", frame, "-vf", filt,
                        "-frames:v", "1", dest], capture_output=True)
        if os.path.isfile(dest):
            out.append(dest)
    return out


def simple_plan(clips, size, fmt):
    """Audio-only MP3 atau video-only GIF tanpa efek rumit."""
    ow, oh = size
    inputs, filters, durs = [], [], []
    for i, c in enumerate(clips):
        s, e = float(c["start"]), float(c["end"])
        outdur = clip_duration(c)
        durs.append(outdur)
        inputs += ["-i", c["path"]]
        if fmt == "gif":
            filters.append(
                f"[{i}:v:0]trim=start={s:.3f}:end={e:.3f},setpts=PTS-STARTPTS,"
                f"fps=12,scale={ow}:{oh}:force_original_aspect_ratio=decrease,"
                f"pad={ow}:{oh}:(ow-iw)/2:(oh-ih)/2[v{i}]")
        else:
            filters.append(
                f"[{i}:a:0]atrim=start={s:.3f}:end={e:.3f},asetpts=PTS-STARTPTS,"
                f"aformat=sample_rates=48000:channel_layouts=stereo[a{i}]"
                if c.get("has_audio") else
                f"anullsrc=r=48000:cl=stereo,atrim=duration={outdur:.3f},"
                f"asetpts=PTS-STARTPTS[a{i}]")
    total = sum(durs)
    if fmt == "gif":
        labels = "".join(f"[v{i}]" for i in range(len(clips)))
        filters.append(f"{labels}concat=n={len(clips)}:v=1:a=0[outv]")
        tail = ["-c:v", "gif", "-loop", "0"]
        mapping = ["-map", "[outv]"]
    else:
        labels = "".join(f"[a{i}]" for i in range(len(clips)))
        filters.append(f"{labels}concat=n={len(clips)}:v=0:a=1,"
                       f"atrim=duration={total:.3f}[outa]")
        tail = ["-c:a", "libmp3lame", "-q:a", "2"]
        mapping = ["-map", "[outa]"]
    args = ([FF, "-y"] + inputs + ["-filter_complex", ";".join(filters)]
            + mapping + ["-t", f"{total:.3f}"] + tail)
    return args, total


def build_plan(clips, texts, music, music_vol, xfade, text_dir,
               size=(W, H), transition="fade", music_fade=(0.0, 0.0),
               audios=None, overlays=None, use_gpu=False,
               normalize_music=False, fmt="mp4", duck_music=False,
               crf=23, bitrate=0, hdr=False):
    """Buat argumen ffmpeg. Teks disimpan di text_dir agar bebas escaping."""
    ow, oh = size
    audios, overlays = audios or [], overlays or []
    if fmt in ("mp3", "gif"):
        return simple_plan(clips, size, fmt)
    inputs, filters, durs = [], [], []
    for i, c in enumerate(clips):
        s, e = float(c["start"]), float(c["end"])
        outdur = clip_duration(c)
        durs.append(outdur)
        speed = max(0.05, float(c.get("speed", 1)))
        extra = COLOR_FILTERS.get(c.get("filter", "Asli"), "")
        vf = ""
        rot = int(c.get("rotate", 0)) % 360
        vf += ",transpose=clock" * (rot // 90) if rot == 90 else ""
        if rot == 180:
            vf = ",transpose=clock,transpose=clock"
        if rot == 270:
            vf = ",transpose=cclock"
        if c.get("flip") == "h":
            vf += ",hflip"
        if c.get("flip") == "v":
            vf += ",vflip"
        crop = float(c.get("crop", 1))
        if 0.2 <= crop < 1:
            vf += f",crop=iw*{crop:.3f}:ih*{crop:.3f}"
        if c.get("stabilize"):
            vf += ",deshake"
        if c.get("_trf"):
            vf += f",vidstabtransform=input={esc_path(c['_trf'])}:smoothing=10"
        if hdr:
            vf += ",tonemap=tonemap=hable:desat=0,format=yuv420p10le"
        if c.get("lut") and os.path.isfile(c["lut"]):
            vf += f",lut3d=file={esc_path(c['lut'])}"
        ck = c.get("color_kfs", [])
        if ck:
            vf += (f",eq=brightness={interp_expr(ck, 'brightness', 0)}:"
                   f"contrast={interp_expr(ck, 'contrast', 1)}:"
                   f"saturation={interp_expr(ck, 'saturation', 1)}")
        curves = c.get("curves", "")
        if curves in ("Midtones", "Shadows", "Highlights"):
            preset = {"Midtones": "all='0/0 0.4/0.55 1/1'",
                      "Shadows": "all='0/0.1 0.4/0.45 1/1'",
                      "Highlights": "all='0/0 0.6/0.7 1/0.95'"}[curves]
            vf += f",curves={preset}"
        inputs += ["-i", c["path"]]
        filters.append(
            f"[{i}:v:0]trim=start={s:.3f}:end={e:.3f},"
            f"setpts=(PTS-STARTPTS)/{speed:.4f}{vf},"
            f"fps={FPS},scale={ow}:{oh}:force_original_aspect_ratio=decrease,"
            f"pad={ow}:{oh}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p"
            f"{',' + extra if extra else ''}[v{i}]")
        afx = f"atrim=start={s:.3f}:end={e:.3f},asetpts=PTS-STARTPTS,{tempo_chain(speed)}"
        fi = float(c.get("fade_in", 0))
        fo = float(c.get("fade_out", 0))
        if fi > 0:
            afx += f",afade=t=in:st=0:d={min(fi, outdur):.3f}"
        if fo > 0:
            afx += (f",afade=t=out:st={max(0, outdur - fo):.3f}:"
                    f"d={min(fo, outdur):.3f}")
        if c.get("has_audio"):
            vol = max(0.0, float(c.get("volume", 1)))
            afx += f",volume={vol:.2f}"
            if c.get("normalize"):
                afx += ",loudnorm=I=-16:TP=-1.5:LRA=11"
            if c.get("denoise"):
                afx += ",afftdn=nf=-25"
            if c.get("dereverb"):
                afx += (",afftdn=nf=-30,highpass=f=120,lowpass=f=6000,"
                        "compand=attacks=0.01:decays=0.2:"
                        "points=-80/-80|-20/-25|0/0")
            pan = max(-1.0, min(1.0, float(c.get("pan", 0))))
            panfx = (f",pan=stereo|c0={((1 - pan) / 2) ** 0.5:.3f}*c0|"
                     f"c1={((1 + pan) / 2) ** 0.5:.3f}*c1")
            filters.append(
                f"[{i}:a:0]{afx},aformat=sample_rates=48000:"
                f"channel_layouts=stereo{panfx}[a{i}]")
        else:
            filters.append(
                f"anullsrc=r=48000:cl=stereo,atrim=duration={outdur:.3f},"
                f"asetpts=PTS-STARTPTS[a{i}]")

    cross = 0.0
    if len(clips) > 1 and xfade > 0:
        cross = max(0.0, min(float(xfade), min(durs) / 2 - 0.01))
    vcur, acc = "v0", durs[0]
    if len(clips) > 1:
        trans = transition if transition in TRANSITIONS else "fade"
        if cross > 0:
            for k in range(1, len(clips)):
                label = f"vx{k}"
                filters.append(
                    f"[{vcur}][v{k}]xfade=transition={trans}:duration={cross:.3f}:"
                    f"offset={acc - cross:.3f}[{label}]")
                vcur, acc = label, acc + durs[k] - cross
        else:
            labels = "".join(f"[v{i}]" for i in range(len(clips)))
            filters.append(f"{labels}concat=n={len(clips)}:v=1:a=0[vc]")
            vcur, acc = "vc", sum(durs)
    total = acc

    alabels = "".join(f"[a{i}]" for i in range(len(clips)))
    filters.append(f"{alabels}concat=n={len(clips)}:v=0:a=1[ac]")
    filters.append(f"[ac]atrim=duration={total:.3f},asetpts=PTS-STARTPTS[ac2]")
    audio_labels = ["ac2"]
    next_input = len(clips)
    if music:
        inputs += ["-stream_loop", "-1", "-i", music]
        mfx = f"atrim=duration={total:.3f},asetpts=PTS-STARTPTS"
        mfi, mfo = float(music_fade[0]), float(music_fade[1])
        if mfi > 0:
            mfx += f",afade=t=in:st=0:d={min(mfi, total):.3f}"
        if mfo > 0:
            mfx += (f",afade=t=out:st={max(0, total - mfo):.3f}:"
                    f"d={min(mfo, total):.3f}")
        mfx += f",volume={music_vol:.2f}"
        if normalize_music:
            mfx += ",loudnorm=I=-16:TP=-1.5:LRA=11"
        filters.append(f"[{next_input}:a:0]{mfx}[mupre]")
        if duck_music:
            filters.append(f"[mupre][ac2]sidechaincompress=threshold=0.02:"
                           f"ratio=6:attack=50:release=300[mu]")
        else:
            filters.append("[mupre]anull[mu]")
        audio_labels.append("mu")
        next_input += 1

    for k, a in enumerate(audios):
        inputs += ["-i", a["path"]]
        st = float(a.get("start", 0))
        en = float(a.get("end", st + 5))
        afx = (f"atrim=start={st:.3f}:end={en:.3f},asetpts=PTS-STARTPTS,"
               f"adelay={int(st * 1000)}:all=1,volume="
               f"{max(0.0, float(a.get('volume', 1))):.2f}")
        if a.get("normalize"):
            afx += ",loudnorm=I=-16:TP=-1.5:LRA=11"
        filters.append(f"[{next_input}:a:0]{afx},aformat=sample_rates=48000:"
                       f"channel_layouts=stereo[ax{k}]")
        audio_labels.append(f"ax{k}")
        next_input += 1

    for k, ov in enumerate(overlays):
        if ov.get("kind") == "image":
            inputs += ["-loop", "1", "-i", ov["path"]]
        else:
            inputs += ["-i", ov["path"]]
        st, en = float(ov.get("start", 0)), float(ov.get("end", 5))
        kfs = ov.get("keyframes", [])
        if ov.get("preset") == "Pop":
            kfs = [{"t": st, "scale": 0.1, "opacity": 0},
                   {"t": st + 0.25, "scale": 1.2, "opacity": 1},
                   {"t": st + 0.5, "scale": ov.get("scale", 0.3), "opacity": 1}]
        elif ov.get("preset") == "Bounce":
            kfs = [dict(k, y=float(k.get("y", ov.get("y", 20))) +
                        40 * abs(__import__("math").sin(
                            (float(k["t"]) - st) * 3.1416)))
                   for k in kfs] if kfs else []
        x = interp_expr(kfs, "x", ov.get("x", 20))
        y = interp_expr(kfs, "y", ov.get("y", 20))
        sc = interp_expr(kfs, "scale", ov.get("scale", 0.3))
        chroma = ov.get("chroma", "")
        chroma_fx = (f",chromakey={chroma}:similarity=0.10:blend=0.01"
                     if chroma else "")
        alpha_static = float(ov.get("opacity", 1.0))
        if kfs:
            alpha_fx = (",format=rgba,geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':"
                        f"a='{interp_expr(kfs, 'opacity', alpha_static, 'T')}'")
        else:
            alpha_fx = f",colorchannelmixer=aa={alpha_static:.4f},format=rgba"
        pre = (f"[{next_input}:v:0]"
               if ov.get("kind") == "image" else
               f"[{next_input}:v:0]trim=start={st:.3f}:end={en:.3f},setpts=PTS-STARTPTS")
        filters.append(
            f"{pre}{chroma_fx},"
            f"scale=w='iw*{sc}':h='ih*{sc}':eval=frame"
            f"{alpha_fx}[ov{k}]")
        filters.append(
            f"[{vcur}][ov{k}]overlay=x={x}:y={y}:"
            f"enable=between(t{C}{st:.3f}{C}{en:.3f})[vo{k}]")
        vcur = f"vo{k}"
        if ov.get("has_audio"):
            afx = (f"atrim=start={st:.3f}:end={en:.3f},asetpts=PTS-STARTPTS,"
                   f"adelay={int(st * 1000)}:all=1,volume="
                   f"{max(0.0, float(ov.get('volume', 1))):.2f}")
            filters.append(f"[{next_input}:a:0]{afx},aformat=sample_rates=48000:"
                           f"channel_layouts=stereo[ova{k}]")
            audio_labels.append(f"ova{k}")
        next_input += 1

    if len(audio_labels) > 1:
        joined = "".join(f"[{label}]" for label in audio_labels)
        filters.append(f"{joined}amix=inputs={len(audio_labels)}:"
                       f"duration=first:dropout_transition=0[am]")
        outa = "am"
    else:
        outa = "ac2"

    positions = {"Atas": "60", "Tengah": "(h-text_h)/2",
                 "Bawah": "h-text_h-60"}
    for j, t in enumerate(texts):
        if not t["text"].strip():
            continue
        st = float(t["start"])
        end = st + float(t["duration"])
        path = os.path.join(text_dir, f"t{j}.txt")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(t["text"])
        font = FONTS.get(t.get("font", "DejaVu Sans"), FONT).replace("\\", "/")
        size = int(t.get("size", 44))
        color = t.get("color", "#ffffff")
        kfs = t.get("keyframes", [])
        xexpr = f"((w-text_w)/2+{interp_expr(kfs, 'x', t.get('xoff', 0))})"
        ybase = positions.get(t["pos"], "h-text_h-60")
        yexpr = f"({ybase}+{interp_expr(kfs, 'y', t.get('yoff', 0))})"
        preset = t.get("preset", "")
        if preset == "Pop":
            kfs = [{"t": st, "scale": 0.4, "opacity": 0},
                   {"t": st + 0.3, "scale": 1.2, "opacity": 1},
                   {"t": st + 0.6, "scale": 1, "opacity": 1}]
        size_arg = (f"({size}*{interp_expr(kfs, 'scale', 1)})" if kfs
                    else str(size))
        opts = (f"fontfile={esc_path(font)}:textfile={esc_path(path)}:"
                f"enable=between(t\\,{st:.3f}\\,{end:.3f}):"
                f"fontsize={size_arg}:fontcolor={color}:"
                f"box=1:boxcolor=black@0.45")
        if t.get("outline"):
            opts += ":borderw=2:bordercolor=black@0.8"
        if kfs:
            opts += f":alpha={interp_expr(kfs, 'opacity', 1)}"
        anim = t.get("anim", "")
        adur = max(0.05, float(t.get("anim_dur", 0.5)))
        if anim == "Fade":
            opts += (f":alpha=if(lt(t\\,{st + adur:.3f})\\,"
                     f"(t-{st:.3f})/{adur:.3f}\\,1)")
        if anim == "Geser":
            xexpr = (f"if(lt(t\\,{st + adur:.3f})\\,{xexpr}-80*"
                     f"(1-(t-{st:.3f})/{adur:.3f})\\,{xexpr})")
        if preset == "Bounce":
            yexpr = f"({yexpr}+40*abs(sin((t-{st:.3f})*3.1416)))"
        if t.get("safe"):
            xexpr = f"max(20{C}min(w-text_w-20{C}{xexpr}))"
            yexpr = f"max(20{C}min(h-text_h-20{C}{yexpr}))"
        filters.append(
            f"[{vcur}]drawtext={opts}:x={xexpr}:y={yexpr}[tx{j}]")
        vcur = f"tx{j}"

    vout = vcur
    if fmt == "webm":
        maps = ["-map", f"[{vout}]", "-map", f"[{outa}]"]
        codec, tail = ["-c:v", "libvpx", "-b:v", f"{int(bitrate or 1000)}k",
                       "-c:a", "libvorbis"], []
    else:
        if use_gpu:
            filters.append(f"[{vcur}]format=nv12,hwupload[vgpu]")
            vout = "vgpu"
        maps = ["-map", f"[{vout}]", "-map", f"[{outa}]"]
        if hdr and not use_gpu:
            codec = ["-c:v", "libx264", "-preset", "fast",
                     "-crf", str(int(crf)), "-pix_fmt", "yuv420p10le"]
        else:
            codec = (["-vaapi_device", "/dev/dri/renderD128", "-c:v", "h264_vaapi"]
                     if use_gpu else
                     (["-c:v", "libx264", "-preset", "veryfast",
                       "-b:v", f"{int(bitrate)}k"] if bitrate > 0 else
                      ["-c:v", "libx264", "-preset", "veryfast",
                       "-crf", str(int(crf)), "-pix_fmt", "yuv420p"]))
        tail = ["-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart"]
    args = ([FF, "-y"] + inputs + ["-filter_complex", ";".join(filters)]
            + maps + ["-t", f"{total:.3f}"] + codec + tail)
    return args, total


def render(args, output, duration=None, on_progress=None, cancel=None):
    if on_progress is None:
        if cancel is not None and cancel.is_set():
            raise RuntimeError("render dibatalkan")
        done = subprocess.run(args + [output], capture_output=True,
                              text=True, timeout=900)
        if done.returncode:
            raise RuntimeError(done.stderr[-1500:])
        return output
    p = subprocess.Popen(args + ["-progress", "pipe:1", "-nostats", output],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, bufsize=1)
    stopped = False
    for line in p.stdout:
        if cancel is not None and cancel.is_set():
            stopped = True
            p.terminate()
            break
        if not on_progress or not duration:
            continue
        sec = None
        try:
            if line.startswith("out_time_us="):
                sec = int(line.split("=", 1)[1]) / 1_000_000
            elif line.startswith("out_time_ms="):
                sec = int(line.split("=", 1)[1]) / 1_000_000
            elif line.startswith("out_time="):
                h, m, s = line.split("=", 1)[1].strip().split(":")
                sec = int(h) * 3600 + int(m) * 60 + float(s)
        except (ValueError, IndexError):
            sec = None
        if sec is not None:
            on_progress(max(0.0, min(1.0, sec / duration)))
    p.wait()
    err = p.stderr.read()
    if stopped:
        raise RuntimeError("render dibatalkan")
    if p.returncode:
        raise RuntimeError(err[-1500:])
    if on_progress:
        on_progress(1.0)
    return output


def prepare_stabilization(clips, td):
    """Pass 1 vidstab: hasil .trf dipakai build_plan saat pass 2."""
    out = []
    for i, c in enumerate(clips):
        if not c.get("vidstab"):
            out.append(c)
            continue
        trf = os.path.join(td, f"stab{i}.trf")
        subprocess.run([FF, "-y", "-v", "error", "-i", c["path"],
                        "-vf", "vidstabdetect=result=" + esc_path(trf) +
                        ":shakiness=5",
                        "-f", "null", "-"], capture_output=True)
        out.append(dict(c, _trf=trf if os.path.isfile(trf) else ""))
    return out


def write_srt(items, path):
    def stamp(sec):
        h, m = int(sec // 3600), int(sec % 3600 // 60)
        s, ms = int(sec % 60), int(round((sec % 1) * 1000))
        if ms == 1000:
            s, ms = s + 1, 0
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"
    lines = []
    for i, t in enumerate(items, 1):
        st = float(t["start"])
        lines += [str(i), f"{stamp(st)} --> {stamp(st + float(t['duration']))}",
                  t["text"], ""]
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    return path


def selftest():
    def have(mod):
        try:
            __import__(mod)
            return True
        except Exception:
            return False
    has_rembg, has_cv2 = have("rembg"), have("cv2")
    def cp(msg):
        print("CHECKPOINT " + msg, flush=True)
    def watchdog():
        time.sleep(900)
        print("WATCHDOG selftest timeout", flush=True)
        os._exit(4)
    threading.Thread(target=watchdog, daemon=True).start()
    cp("start")
    tmp = tempfile.mkdtemp(prefix="klip-test-")
    a, b, out = (os.path.join(tmp, x) for x in ("a.mp4", "b.mp4", "out.mp4"))
    base = [FF, "-y", "-v", "error"]
    cp("generate clips")
    subprocess.run(base + ["-f", "lavfi", "-i", "testsrc=size=320x180:rate=15:d=2",
                           "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                           "-c:v", "libx264", "-c:a", "aac", "-shortest", a], check=True)
    subprocess.run(base + ["-f", "lavfi", "-i", "testsrc2=size=320x180:rate=15:d=2",
                           "-c:v", "libx264", b], check=True)
    clips = [{"path": a, "start": 0, "end": 2, "has_audio": True},
             {"path": b, "start": 0, "end": 2, "has_audio": False}]
    music = os.path.join(tmp, "music.mp3")
    subprocess.run(base + ["-f", "lavfi", "-i", "sine=frequency=660:duration=4",
                           "-c:a", "libmp3lame", music], check=True)
    texts = [{"text": "Halo: Dunia, bro's", "start": 0.5, "duration": 1, "pos": "Bawah"}]
    with tempfile.TemporaryDirectory(prefix="klip-txt-") as td:
        args, total = build_plan(clips, texts, None, 0.3, 0.4, td)
        cp("render basic")
        render(args, out)
    got = probe(out)
    assert abs(got["duration"] - 3.6) < 0.6, got
    assert got["has_audio"], "audio hilang"
    info = json.loads(subprocess.check_output(
        [FP, "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height", "-of", "json", out], text=True))["streams"][0]
    assert (info["width"], info["height"]) == (W, H), info
    solo = os.path.join(tmp, "solo.mp4")
    with tempfile.TemporaryDirectory(prefix="klip-txt-") as td:
        args, total = build_plan(clips[:1], [], music, 0.4, 0, td,
                                 music_fade=(0.2, 0.2))
        cp("render music")
        render(args, solo)
    assert abs(probe(solo)["duration"] - 2) < 0.4, probe(solo)

    fancy = os.path.join(tmp, "fancy.mp4")
    fancy_clips = [
        dict(clips[0], speed=2, filter="Hitam putih", fade_in=0.2, fade_out=0.2,
             volume=0.8),
        dict(clips[1], speed=2, filter="Cerah"),
    ]
    fancy_texts = [
        dict(texts[0], font="DejaVu Mono", size=32, color="#ffcc00",
             xoff=20, yoff=-30, anim="Fade", anim_dur=0.3),
        {"text": "Geser", "start": 1.2, "duration": 0.5, "pos": "Atas",
         "anim": "Geser", "anim_dur": 0.3, "size": 28},
    ]
    with tempfile.TemporaryDirectory(prefix="klip-txt-") as td:
        args, total = build_plan(fancy_clips, fancy_texts, None, 0.3, 0.3, td,
                                 size=(640, 360), transition="wipeleft")
        cp("render fancy")
        render(args, fancy)
    fp = probe(fancy)
    fs = json.loads(subprocess.check_output(
        [FP, "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height", "-of", "json", fancy], text=True))["streams"][0]
    assert abs(fp["duration"] - 1.7) < 0.5, fp
    assert (fs["width"], fs["height"]) == (640, 360), fs
    heavy = os.path.join(tmp, "heavy.mp4")
    kf_text = {"text": "Kunci", "start": 0.2, "duration": 1.3, "pos": "Atas",
               "keyframes": [{"t": 0.2, "x": 0, "y": 0, "scale": 0.6,
                              "opacity": 0.2},
                             {"t": 1.4, "x": 40, "y": 10, "scale": 1.2,
                              "opacity": 1.0}]}
    with tempfile.TemporaryDirectory(prefix="klip-txt-") as td:
        args, total = build_plan(
            clips[:1], [kf_text], None, 0.3, 0, td, size=(640, 360),
            audios=[{"path": music, "start": 0.4, "end": 1.4, "volume": 0.5}],
            overlays=[{"path": b, "start": 0.2, "end": 1.6, "x": 20, "y": 20,
                       "scale": 0.3, "opacity": 0.8, "has_audio": False,
                       "keyframes": [{"t": 0.2, "x": 20, "y": 20, "scale": 0.2,
                                      "opacity": 0.3},
                                     {"t": 1.5, "x": 300, "y": 100,
                                      "scale": 0.4, "opacity": 1.0}]}])
        cp("render heavy")
        render(args, heavy)
    hp = probe(heavy)
    assert abs(hp["duration"] - 2) < 0.4, hp
    assert hp["has_audio"]
    assert abs(hp["duration"] - 2) < 0.4, hp
    assert hp["has_audio"]
    print(f"SELFTEST OK multi-track+PiP+keyframe: {hp['duration']:.2f}s")

    fx = os.path.join(tmp, "fx.mp4")
    with tempfile.TemporaryDirectory(prefix="klip-txt-") as td:
        args, total = build_plan(
            [dict(clips[0], rotate=90, flip="h", crop=0.8,
                  stabilize=True, normalize=True)], [], None, 0.3, 0, td,
            size=(320, 180),
            overlays=[{"path": b, "start": 0.2, "end": 1.4, "x": 10,
                       "y": 10, "scale": 0.3, "opacity": 1,
                       "chroma": "0x00FF00"}],
            normalize_music=True)
        cp("render fx")
        render(args, fx)
    assert probe(fx)["has_audio"]
    with tempfile.TemporaryDirectory(prefix="klip-txt-") as td:
        gpu_args, _ = build_plan(clips[:1], [], None, 0.3, 0, td,
                                 use_gpu=True)
        assert "h264_vaapi" in gpu_args
    print("SELFTEST OK transform+normalize+chroma+GPU args")

    with tempfile.TemporaryDirectory(prefix="klip-txt-") as td:
        png = os.path.join(td, "stiker.png")
        subprocess.run([FF, "-y", "-v", "error", "-f", "lavfi",
                        "-i", "testsrc=size=80x80:d=1", "-frames:v", "1", png],
                       check=True)
        prepared = prepare_stabilization([dict(clips[0], vidstab=True)], td)
        assert prepared[0].get("_trf")
        args, _ = build_plan(
            prepared, [], music, 0.3, 0, td,
            size=(320, 180), duck_music=True,
            overlays=[{"path": png, "kind": "image", "start": 0, "end": 1,
                       "x": 10, "y": 10, "scale": 0.5, "opacity": 1}])
        joined = " ".join(str(x) for x in args)
        assert "vidstabtransform" in joined and "sidechaincompress" in joined
        assert "-loop" in args and "stiker.png" in joined
        args2, total = build_plan(prepared, [], None, 0.3, 0, td,
                                  size=(320, 180))
        cp("render stab")
        render(args2, os.path.join(td, "stab.mp4"))
        cp("render formats")
        for ext, fmt in (("mp3", "mp3"), ("gif", "gif"), ("webm", "webm")):
            a3, _ = build_plan(clips[:1], [], None, 0.3, 0, td,
                               size=(320, 180), fmt=fmt)
            render(a3, os.path.join(td, "out." + ext))
    print("SELFTEST OK vidstab/duck/PNG stiker/GIF/WebM/MP3")

    cube = os.path.join(tmp, "test.cube")
    with open(cube, "w", encoding="utf-8") as fh:
        fh.write('TITLE "test"\nLUT_3D_SIZE 2\n')
        for r in (0, 1):
            for g in (0, 1):
                for b in (0, 1):
                    fh.write(f"{r} {g} {b}\n")
    graded = os.path.join(tmp, "graded.mp4")
    with tempfile.TemporaryDirectory(prefix="klip-txt-") as td:
        args, _ = build_plan(
            [dict(clips[0], lut=cube, curves="Midtones", denoise=True)],
            [{"text": "Aman", "start": 0, "duration": 1, "pos": "Bawah",
              "outline": True, "safe": True}], None, 0.3, 0, td,
            size=(320, 180))
        cp("render graded")
        render(args, graded)
    assert probe(graded)["has_audio"]
    spng = os.path.join(tmp, "stiker2.png")
    subprocess.run([FF, "-y", "-v", "error", "-f", "lavfi",
                    "-i", "testsrc=size=80x80:d=1", "-frames:v", "1", spng],
                   check=True)
    if has_rembg:
        nobg = remove_background_image(spng)
        assert os.path.isfile(nobg)
    else:
        print("SKIP rembg: paket tidak tersedia di platform ini")
    moving = os.path.join(tmp, "moving.mp4")
    subprocess.run([FF, "-y", "-v", "error", "-f", "lavfi", "-i",
                    "color=c=black:s=160x90:d=2,drawtext=text='X':x='t*60':"
                    "y=30:fontsize=40:fontcolor=white", "-c:v", "libx264",
                    moving], check=True)
    if has_cv2:
        keys = track_point_video(moving, 10, 50, 0, 1)
        assert len(keys) >= 2 and keys[-1]["x"] > keys[0]["x"], keys[:2]
    else:
        print("SKIP tracking: cv2 tidak tersedia di platform ini")
    print("SELFTEST OK LUT/curves/denoise/outline/safe/rembg/tracking")

    with tempfile.TemporaryDirectory(prefix="klip-txt-") as td:
        args, _ = build_plan(
            [dict(clips[0], pan=0.5, dereverb=True,
                  color_kfs=[{"t": 0, "brightness": 0, "contrast": 1,
                              "saturation": 1},
                             {"t": 1.5, "brightness": 0.1, "contrast": 1.2,
                              "saturation": 1.1}])],
            [{"text": "Pop", "start": 0, "duration": 1, "pos": "Atas",
              "preset": "Pop"}], None, 0.3, 0, td, size=(320, 180), crf=30)
        joined = " ".join(str(x) for x in args)
        assert "pan=stereo" in joined and "compand" in joined
        assert "eq=brightness" in joined and "-crf" in args
        cp("render pan")
        render(args, os.path.join(td, "pan.mp4"))
        bgout = os.path.join(td, "nobg.webm")
        if has_rembg and has_cv2:
            _, frames = remove_background_video(a, bgout, max_frames=8)
            assert frames > 0 and os.path.isfile(bgout)
        if has_cv2:
            tracks = track_object_video(moving, 0, (0, 30, 30, 30))
            assert len(tracks) >= 2
        assert len(make_scopes(moving, td)) == 2
        smooth = interp_expr([{"t": 0, "x": 0}, {"t": 1, "x": 10}],
                             "x", 0, ease="Smooth")
        assert "if(lt" in smooth
    args, _ = build_plan(clips[:1], [], None, 0.3, 0, tmp,
                         bitrate=800, size=(320, 180))
    assert "-b:v" in args and "800k" in args
    print("SELFTEST OK easing/pan/dereverb/color-kf/preset/bgvideo/object/scope/bitrate")

    with tempfile.TemporaryDirectory(prefix="klip-txt-") as td:
        hdr_args, _ = build_plan(clips[:1], [], None, 0.3, 0, td,
                                 size=(320, 180), hdr=True)
        assert "libx264" in hdr_args and "yuv420p10le" in hdr_args
        cp("render hdr")
        render(hdr_args, os.path.join(td, "hdr.mp4"))
        if has_cv2:
            many = track_objects_video(moving, 0,
                                       [(0, 30, 30, 30), (10, 30, 30, 30)])
            assert len(many) == 2
    print("SELFTEST OK HDR tone-map/multi-object tracking")

    print(f"SELFTEST OK xfade+teks: {got['duration']:.2f}s {info['width']}x{info['height']} "
          f"audio=ya | single+musik: {probe(solo)['duration']:.2f}s | "
          f"speed+filter+wipe+anim+9:16: {fp['duration']:.2f}s")
    print("output:", out)


class Timeline(Gtk.DrawingArea):
    """Timeline tiga trek: V1, A1, T1, dengan ruler dan playhead."""
    LABEL_W, RULER_H, ROW_H = 68, 26, 28

    def __init__(self, app):
        super().__init__()
        self.app = app
        self.zoom = 55.0
        self.playhead = 0.0
        self.drag = None
        self.thumbs = {}
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK
                        | Gdk.EventMask.POINTER_MOTION_MASK
                        | Gdk.EventMask.BUTTON_RELEASE_MASK
                        | Gdk.EventMask.SCROLL_MASK)
        self.connect("draw", self.on_draw)
        self.connect("button-press-event", self.on_press)
        self.connect("motion-notify-event", self.on_motion)
        self.connect("button-release-event", self.on_release)
        self.connect("scroll-event", self.on_scroll)
        self.drag_dest_set(Gtk.DestDefaults.ALL,
                           [Gtk.TargetEntry.new("text/uri-list", 0, 0)],
                           Gdk.DragAction.COPY)
        self.connect("drag-data-received", self.on_drop)
        self.set_size_request(700, self.RULER_H + 5 * self.ROW_H)

    def x_for(self, t):
        return self.LABEL_W + t * self.zoom

    def thumb(self, c):
        key = (c["path"], round(float(c["start"]), 1))
        if key in self.thumbs:
            return self.thumbs[key]
        folder = THUMB_DIR
        os.makedirs(folder, exist_ok=True)
        name = hashlib.md5((key[0] + str(key[1])).encode()).hexdigest()[:12]
        image = os.path.join(folder, name + ".png")
        if not os.path.isfile(image):
            subprocess.run([FF, "-y", "-v", "error", "-ss", f"{key[1]:.2f}",
                            "-i", key[0], "-frames:v", "1", "-vf",
                            "scale=88:-1", image], capture_output=True)
        try:
            pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(image, 44, 22, True)
        except Exception:
            pix = None
        self.thumbs[key] = pix
        return pix

    def on_draw(self, area, cr):
        w = self.get_allocated_width()
        h = self.get_allocated_height()
        cr.set_source_rgb(0.10, 0.11, 0.13)
        cr.paint()
        cr.select_font_face("Sans")
        cr.set_font_size(10)
        cr.set_source_rgb(0.16, 0.17, 0.20)
        cr.rectangle(0, 0, w, self.RULER_H)
        cr.fill()
        step = 1 if self.zoom >= 45 else 2
        t = 0
        while self.x_for(t) < w:
            x = self.x_for(t)
            cr.set_source_rgb(0.45, 0.47, 0.52)
            cr.move_to(x, 0)
            cr.line_to(x, self.RULER_H)
            cr.set_line_width(1)
            cr.stroke()
            cr.set_source_rgb(0.72, 0.74, 0.78)
            cr.move_to(x + 3, 16)
            cr.show_text(f"{t}s")
            t += step
        names = ("V1", "V2", "A1", "A2", "T1")
        for r, name in enumerate(names):
            y = self.RULER_H + r * self.ROW_H
            cr.set_source_rgb(0.14, 0.15, 0.18)
            cr.rectangle(0, y, w, self.ROW_H)
            cr.fill()
            cr.set_source_rgb(0.80, 0.81, 0.84)
            cr.move_to(12, y + 26)
            cr.show_text(name)
            cr.set_source_rgb(0.19, 0.20, 0.24)
            cr.rectangle(self.LABEL_W, y + 2, w - self.LABEL_W, self.ROW_H - 4)
            cr.fill()
        y0 = self.RULER_H
        x = self.LABEL_W
        for i, c in enumerate(self.app.clips):
            dur = clip_duration(c)
            cw = max(8.0, dur * self.zoom)
            chosen = i == self.app.selected()
            cr.set_source_rgb(*((0.20, 0.47, 0.78) if chosen else (0.13, 0.32, 0.53)))
            cr.rectangle(x + 1, y0 + 5, cw - 2, self.ROW_H - 10)
            cr.fill()
            if chosen:
                cr.set_source_rgb(1.0, 0.72, 0.22)
                cr.rectangle(x + 1, y0 + 5, cw - 2, self.ROW_H - 10)
                cr.stroke()
            pix = self.thumb(c)
            if pix is not None:
                Gdk.cairo_set_source_pixbuf(cr, pix, x + 4, y0 + 5)
                cr.paint()
            cr.set_source_rgb(0.72, 0.84, 1.0)
            cr.rectangle(x + 1, y0 + 5, 3, self.ROW_H - 10)
            cr.rectangle(x + cw - 4, y0 + 5, 3, self.ROW_H - 10)
            cr.fill()
            cr.set_source_rgb(1, 1, 1)
            cr.move_to(x + 6, y0 + 19)
            cr.show_text(os.path.basename(c["path"])[:22])
            x += cw
        for k, ov in enumerate(self.app.overlays):
            tx = self.x_for(ov.get("start", 0))
            tw = max(10.0, (float(ov.get("end", 5)) - float(ov.get("start", 0))) * self.zoom)
            cr.set_source_rgb(0.36, 0.30, 0.72)
            cr.rectangle(tx + 1, y0 + self.ROW_H + 5, tw - 2, self.ROW_H - 10)
            cr.fill()
            cr.set_source_rgb(1, 1, 1)
            cr.move_to(tx + 6, y0 + self.ROW_H + 19)
            cr.show_text("PiP " + os.path.basename(ov["path"])[:12])
        if self.app.music:
            wp = self.wave(self.app.music)
            if wp is not None:
                Gdk.cairo_set_source_pixbuf(cr, wp, self.LABEL_W,
                                            y0 + 2 * self.ROW_H + 3)
                cr.paint()
            tw = max(10.0, self.app.total_duration() * self.zoom)
            cr.set_source_rgb(0.16, 0.52, 0.36)
            cr.rectangle(self.LABEL_W + 1, y0 + 2 * self.ROW_H + 5,
                         tw - 2, self.ROW_H - 10)
            cr.fill()
            cr.set_source_rgb(1, 1, 1)
            cr.move_to(self.LABEL_W + 6, y0 + 2 * self.ROW_H + 19)
            cr.show_text("Musik")
        for a in self.app.audios:
            tx = self.x_for(a.get("start", 0))
            wp = self.wave(a["path"])
            if wp is not None:
                Gdk.cairo_set_source_pixbuf(cr, wp, tx, y0 + 3 * self.ROW_H + 3)
                cr.paint()
            tw = max(10.0, (float(a.get("end", 5)) - float(a.get("start", 0))) * self.zoom)
            cr.set_source_rgb(0.16, 0.46, 0.40)
            cr.rectangle(tx + 1, y0 + 3 * self.ROW_H + 5, tw - 2, self.ROW_H - 10)
            cr.fill()
            cr.set_source_rgb(1, 1, 1)
            cr.move_to(tx + 6, y0 + 3 * self.ROW_H + 19)
            cr.show_text(os.path.basename(a["path"])[:16])
        for t in self.app.texts:
            tx = self.x_for(t["start"])
            tw = max(10.0, t["duration"] * self.zoom)
            cr.set_source_rgb(0.60, 0.34, 0.68)
            cr.rectangle(tx + 1, y0 + 4 * self.ROW_H + 5, tw - 2, self.ROW_H - 10)
            cr.fill()
            cr.set_source_rgb(1, 1, 1)
            cr.move_to(tx + 6, y0 + 4 * self.ROW_H + 19)
            cr.show_text(t["text"][:18])
        px = self.x_for(self.playhead)
        cr.set_source_rgb(1.0, 0.38, 0.32)
        cr.set_line_width(2)
        cr.move_to(px, 0)
        cr.line_to(px, h)
        cr.stroke()
        return True

    def on_press(self, area, ev):
        if ev.y < self.RULER_H:
            self.playhead = max(0.0, (ev.x - self.LABEL_W) / self.zoom)
            self.queue_draw()
            return True
        if ev.y < self.RULER_H + self.ROW_H:
            pos = (ev.x - self.LABEL_W) / self.zoom
            cur = 0.0
            for i, c in enumerate(self.app.clips):
                dur = clip_duration(c)
                if cur <= pos < cur + dur:
                    self.app.select_clip(i)
                    local = pos - cur
                    edge = min(8.0 / self.zoom, dur * 0.2)
                    mode = ("left" if local < edge else
                            "right" if dur - local < edge else "move")
                    self.drag = {"i": i, "mode": mode, "x": ev.x,
                                 "start": c["start"], "end": c["end"],
                                 "t0": cur, "pushed": False}
                    break
                cur += dur
        return True

    def snap(self, t, skip=None):
        candidates = [self.playhead]
        acc = 0.0
        for i, c in enumerate(self.app.clips):
            width = clip_duration(c)
            if i != skip:
                candidates += [acc, acc + width]
            acc += width
        for value in candidates:
            if abs(t - value) * self.zoom <= 8:
                return value
        return t

    def on_motion(self, area, ev):
        if not self.drag:
            return False
        d = self.drag
        if d["i"] >= len(self.app.clips):
            return False
        c = self.app.clips[d["i"]]
        dx = (ev.x - d["x"]) / self.zoom
        if not d["pushed"]:
            self.app.push_undo()
            d["pushed"] = True
        speed = max(0.05, float(c.get("speed", 1)))
        t0, dur = d["t0"], clip_duration(c)
        if d["mode"] == "left":
            edge = max(t0, min(self.snap(t0 + dx, d["i"]), t0 + dur - 0.05))
            c["start"] = max(0.0, min(d["start"] + (edge - t0) * speed,
                                     c["end"] - 0.05))
            self.app.refresh()
        elif d["mode"] == "right":
            edge = max(t0 + 0.05, self.snap(t0 + dur + dx, d["i"]))
            c["end"] = c["start"] + max(0.05, edge - t0) * speed
            self.app.refresh()
        else:
            pos = self.snap((ev.x - self.LABEL_W) / self.zoom, d["i"])
            target, acc = 0, 0.0
            for j, other in enumerate(self.app.clips):
                width = clip_duration(other)
                if pos >= acc + width / 2:
                    target = j + 1
                acc += width
            target = min(target, len(self.app.clips) - 1)
            if target != d["i"]:
                item = self.app.clips.pop(d["i"])
                self.app.clips.insert(target, item)
                d["i"] = target
                self.app.sel = target
                self.app.refresh()
        return True

    def on_release(self, area, ev):
        self.drag = None
        return True

    def on_drop(self, widget, ctx, x, y, data, info, time):
        paths = []
        if data:
            for uri in data.get_uris():
                if isinstance(uri, bytes):
                    uri = uri.decode()
                path = urllib.parse.unquote(urllib.parse.urlparse(uri).path)
                if os.path.isfile(path):
                    paths.append(path)
        if paths:
            self.app.add_paths(paths)
        Gtk.drag_finish(ctx, bool(paths), False, time)
        return True

    def wave(self, path):
        key = (path, "wave")
        if key in self.thumbs:
            return self.thumbs[key]
        folder = THUMB_DIR
        os.makedirs(folder, exist_ok=True)
        name = "wave_" + hashlib.md5(path.encode()).hexdigest()[:12] + ".png"
        image = os.path.join(folder, name)
        if not os.path.isfile(image):
            subprocess.run([FF, "-y", "-v", "error", "-i", path,
                            "-filter_complex", "showwavespic=s=400x40",
                            "-frames:v", "1", image], capture_output=True)
        try:
            pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(image, 400, 22, True)
        except Exception:
            pix = None
        self.thumbs[key] = pix
        return pix

    def on_scroll(self, area, ev):
        if ev.state & Gdk.ModifierType.CONTROL_MASK:
            factor = 1.15 if ev.direction == Gdk.ScrollDirection.UP else 1 / 1.15
            self.app.set_zoom(factor)
            return True
        return False


class App:
    def __init__(self):
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", True)
        css = (b"window { background-color: #1e1f22; } "
               b".preview { background-color: #000; } "
               b".text-handle { background-color: rgba(255,180,40,0.35); "
               b"color: #fff; padding: 2px 6px; }")
        provider = Gtk.CssProvider()
        provider.load_from_data(css)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        self.clips, self.texts = [], []
        self.audios, self.overlays = [], []
        self.music, self.music_vol = None, 0.35
        self.size, self.transition = (W, H), "fade"
        self._cancel = None
        self._selecting_text = False
        self.preview_all_file = None
        self.preview_total = 0.0
        self.preview_dirs = []
        self.scrubbing = False
        self.text_handle = None
        self.rt_items, self.rt_index, self.rt_mode = [], 0, False
        self.live_proc = self.live_pipe = self.live_src = None
        self.live_wid = 0
        self.sel = None
        self.playbin = self.sink = None
        self._busy = self._selecting = self._restoring = False
        self._cut_undo_pending = False
        self.undo_stack, self.redo_stack = [], []
        self.clipboard = None
        self.shortcuts = {"split": "s", "play": "space", "delete": "Delete",
                          "copy": "c", "paste": "v", "duplicate": "d"}
        if os.path.isfile(SHORTCUT_FILE):
            try:
                with open(SHORTCUT_FILE, encoding="utf-8") as fh:
                    self.shortcuts.update(json.load(fh))
            except Exception:
                pass
        self.win = Gtk.Window(title="CutZone")
        screen = Gdk.Screen.get_default()
        self.win.set_default_size(min(1360, screen.get_width() - 80),
                                  min(820, screen.get_height() - 100))
        self.win.set_resizable(True)
        self.win.set_position(Gtk.WindowPosition.CENTER)
        self.win.connect("destroy", lambda *_: Gtk.main_quit())
        hb = Gtk.HeaderBar(title="CutZone", subtitle="Editor video lokal")
        hb.set_show_close_button(True)
        exp = Gtk.Button(label="Ekspor MP4")
        exp.connect("clicked", self.export)
        hb.pack_end(exp)
        sav = Gtk.Button(label="Simpan")
        sav.connect("clicked", self.save_as)
        hb.pack_start(sav)
        opn = Gtk.Button(label="Buka")
        opn.connect("clicked", self.open_as)
        hb.pack_start(opn)
        pop = Gtk.Menu()
        for label, fn in (("Proyek terakhir", self.show_recent),
                          ("Ubah shortcut", self.edit_shortcuts),
                          ("Template", self.template_menu),
                          ("Riwayat undo", self.show_history),
                          ("Ganti tema", self.toggle_theme),
                          ("Pulihkan versi", self.recover_project),
                          ("Batch export", self.batch_export),
                          ("Daftar shortcut", self.show_shortcuts),
                          ("Pas ke layar", self.fit_screen),
                          ("Scopes warna", self.show_scopes),
                          ("Tambah ke antrean", self.add_to_queue),
                          ("Proses antrean", self.run_queue)):
            item = Gtk.MenuItem(label=label)
            item.connect("activate", fn)
            pop.append(item)
        pop.show_all()
        menu = Gtk.MenuButton(label="Menu")
        menu.set_popup(pop)
        hb.pack_start(menu)
        self.win.set_titlebar(hb)
        self.win.connect("key-press-event", self.on_key)

        main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.win.add(main)
        work = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        main.pack_start(work, True, True, 0)

        rail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        rail.set_size_request(76, -1)
        rail.set_border_width(6)
        work.pack_start(rail, False, False, 0)
        icons = (("Media", "folder-symbolic"),
                 ("Audio", "audio-input-microphone-symbolic"),
                 ("Teks", "accessories-text-editor-symbolic"),
                 ("Transisi", "preferences-system-symbolic"),
                 ("Overlay", "video-x-generic"))
        for idx, (name, icon) in enumerate(icons):
            b = Gtk.Button()
            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            inner.pack_start(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON),
                             False, False, 0)
            inner.pack_start(Gtk.Label(label=name), False, False, 0)
            b.add(inner)
            b.set_tooltip_text(name)
            b.connect("clicked", lambda *_ , n=idx: self.left.set_current_page(n))
            rail.pack_start(b, False, False, 0)

        self.left = Gtk.Notebook()
        self.left.set_show_tabs(False)
        self.left.set_size_request(255, -1)
        left_scroll = Gtk.ScrolledWindow()
        left_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        left_scroll.add(self.left)
        left_scroll.set_min_content_height(180)
        work.pack_start(left_scroll, False, False, 0)
        media = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.left.append_page(media, Gtk.Label(label="Media"))
        add = Gtk.Button(label="+ Tambah video")
        add.connect("clicked", self.add_video)
        media.pack_start(add, False, False, 6)
        self.store = Gtk.ListStore(int, str, str, str, str)
        self.tree = Gtk.TreeView(model=self.store)
        for i, title in enumerate(("No", "Berkas", "In", "Out", "Durasi")):
            self.tree.append_column(Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=i))
        self.tree.get_selection().connect("changed", self.on_tree_select)
        sc = Gtk.ScrolledWindow()
        sc.add(self.tree)
        media.pack_start(sc, True, True, 0)

        audio = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.left.append_page(audio, Gtk.Label(label="Audio"))
        audio.pack_start(Gtk.Label(label="Musik latar"), False, False, 6)
        self.music_btn = Gtk.FileChooserButton(title="Pilih musik")
        self.music_btn.connect("file-set", self.on_music)
        audio.pack_start(self.music_btn, False, False, 0)
        clear = Gtk.Button(label="Hapus musik")
        clear.connect("clicked", lambda *_: (setattr(self, "music", None),
                                             self.music_btn.set_filename(""),
                                             self.timeline.queue_draw()))
        audio.pack_start(clear, False, False, 0)
        audio.pack_start(Gtk.Label(label="Volume"), False, False, 0)
        self.vol = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 0.05)
        self.vol.set_value(self.music_vol)
        self.vol.connect("value-changed", self.on_music_volume)
        audio.pack_start(self.vol, False, False, 0)
        self.spin_mfade_in = Gtk.SpinButton.new_with_range(0, 5, 0.1)
        self.spin_mfade_out = Gtk.SpinButton.new_with_range(0, 5, 0.1)
        self.chk_norm_music = Gtk.CheckButton(label="Normalisasi musik")
        self.chk_norm_music.connect("toggled", lambda *_: self.autosave())
        audio.pack_start(self.chk_norm_music, False, False, 0)
        self.chk_duck = Gtk.CheckButton(label="Ducking: musik turun saat ada suara")
        self.chk_duck.connect("toggled", lambda *_: self.autosave())
        audio.pack_start(self.chk_duck, False, False, 0)
        for row, (lab, w) in enumerate((("Fade in musik", self.spin_mfade_in),
                                        ("Fade out musik", self.spin_mfade_out))):
            audio.pack_start(Gtk.Label(label=lab), False, False, 0)
            audio.pack_start(w, False, False, 0)
            w.connect("value-changed", lambda *_: self.autosave())

        tp = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.left.append_page(tp, Gtk.Label(label="Teks"))
        self.txt = Gtk.Entry()
        self.txt.set_placeholder_text("Tulis teks")
        tp.pack_start(self.txt, False, False, 6)
        tr = Gtk.Grid(column_spacing=4, row_spacing=4)
        tr.set_border_width(6)
        tp.pack_start(tr, False, False, 0)
        self.spin_tstart = Gtk.SpinButton.new_with_range(0, 99999, 0.1)
        self.spin_tdur = Gtk.SpinButton.new_with_range(0.1, 99999, 0.1)
        self.spin_tdur.set_value(2)
        self.pos = Gtk.ComboBoxText()
        for p in ("Atas", "Tengah", "Bawah"):
            self.pos.append_text(p)
        self.pos.set_active(2)
        for col, (lab, widget) in enumerate((("Mulai", self.spin_tstart),
                                             ("Durasi", self.spin_tdur),
                                             ("Posisi", self.pos))):
            tr.attach(Gtk.Label(label=lab), col, 0, 1, 1)
            tr.attach(widget, col, 1, 1, 1)
        addtxt = Gtk.Button(label="+ Tambah teks")
        addtxt.connect("clicked", self.add_text)
        tr.attach(addtxt, 0, 2, 3, 1)
        self.tstore = Gtk.ListStore(int, str, str, str)
        self.ttree = Gtk.TreeView(model=self.tstore)
        for i, title in enumerate(("Teks", "Mulai", "Durasi")):
            self.ttree.append_column(
                Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=i + 1))
        ts = Gtk.ScrolledWindow()
        ts.add(self.ttree)
        tp.pack_start(ts, True, True, 0)
        rm = Gtk.Button(label="Hapus teks terpilih")
        rm.connect("clicked", self.remove_text)
        tp.pack_start(rm, False, False, 6)
        tg = Gtk.Grid(column_spacing=4, row_spacing=4)
        tg.set_border_width(6)
        tp.pack_start(tg, False, False, 0)
        self.font_combo = Gtk.ComboBoxText()
        for name in FONTS:
            self.font_combo.append_text(name)
        self.font_combo.set_active(0)
        self.spin_tsize = Gtk.SpinButton.new_with_range(8, 160, 1)
        self.spin_tsize.set_value(44)
        self.color_btn = Gtk.ColorButton()
        self.color_btn.set_rgba(Gdk.RGBA(1, 1, 1, 1))
        self.anim_combo = Gtk.ComboBoxText()
        for name in ("Tidak ada", "Fade", "Geser"):
            self.anim_combo.append_text(name)
        self.anim_combo.set_active(0)
        self.spin_animdur = Gtk.SpinButton.new_with_range(0.1, 3, 0.1)
        self.spin_animdur.set_value(0.5)
        self.spin_xoff = Gtk.SpinButton.new_with_range(-600, 600, 5)
        self.spin_yoff = Gtk.SpinButton.new_with_range(-340, 340, 5)
        self.spin_xoff.set_value(0)
        self.spin_yoff.set_value(0)
        for row, (lab, w) in enumerate((("Font", self.font_combo),
                                        ("Ukuran", self.spin_tsize),
                                        ("Warna", self.color_btn),
                                        ("Animasi", self.anim_combo),
                                        ("Durasi anim", self.spin_animdur),
                                        ("X", self.spin_xoff),
                                        ("Y", self.spin_yoff))):
            tg.attach(Gtk.Label(label=lab), 0, row, 1, 1)
            tg.attach(w, 1, row, 1, 1)
        for w in (self.font_combo, self.spin_tsize, self.color_btn,
                  self.anim_combo, self.spin_animdur, self.spin_xoff, self.spin_yoff):
            sig = ("color-set" if isinstance(w, Gtk.ColorButton) else
                   "changed" if isinstance(w, Gtk.ComboBoxText) else "value-changed")
            w.connect(sig, self.on_text_prop)
        self.pos_area = Gtk.DrawingArea()
        self.pos_area.set_size_request(240, 135)
        self.pos_area.add_events(Gdk.EventMask.BUTTON_PRESS_MASK
                                 | Gdk.EventMask.POINTER_MOTION_MASK)
        self.pos_area.connect("draw", self.on_pos_draw)
        self.pos_area.connect("button-press-event", self.on_pos_press)
        self.pos_area.connect("motion-notify-event", self.on_pos_press)
        tp.pack_start(self.pos_area, False, False, 0)
        self.ttree.get_selection().connect("changed", self.on_text_select)
        ac = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        ac.set_border_width(6)
        tp.pack_start(ac, False, False, 0)
        ac.pack_start(Gtk.Label(label="Auto-caption (Whisper lokal)"), False, False, 0)
        self.cap_model = Gtk.ComboBoxText()
        for m in ("tiny", "base", "small"):
            self.cap_model.append_text(m)
        self.cap_model.set_active(0)
        self.cap_lang = Gtk.ComboBoxText()
        for label in ("Auto", "Indonesia (id)", "Inggris (en)"):
            self.cap_lang.append_text(label)
        self.cap_lang.set_active(1)
        crow = Gtk.Box(spacing=4)
        crow.pack_start(self.cap_model, False, False, 0)
        crow.pack_start(self.cap_lang, False, False, 0)
        ac.pack_start(crow, False, False, 0)
        self.cap_words = Gtk.CheckButton(label="Kata per kata")
        ac.pack_start(self.cap_words, False, False, 0)
        self.cap_style = Gtk.ComboBoxText()
        for style in ("Putih", "Kuning", "Bergantian"):
            self.cap_style.append_text(style)
        self.cap_style.set_active(0)
        ac.pack_start(self.cap_style, False, False, 0)
        capbtn = Gtk.Button(label="Caption klip terpilih")
        capbtn.connect("clicked", self.auto_caption)
        ac.pack_start(capbtn, False, False, 0)
        srtbtn = Gtk.Button(label="Ekspor SRT")
        srtbtn.connect("clicked", self.export_srt)
        ac.pack_start(srtbtn, False, False, 0)
        self.sticker_combo = Gtk.ComboBoxText()
        for glyph in ("★", "♥", "●", "◆", "▲"):
            self.sticker_combo.append_text(glyph)
        self.sticker_combo.set_active(0)
        self.preset_combo = Gtk.ComboBoxText()
        for v in ("Biasa", "Pop", "Bounce"):
            self.preset_combo.append_text(v)
        self.preset_combo.set_active(0)
        srow2 = Gtk.Box(spacing=4)
        srow2.pack_start(Gtk.Label(label="Animasi"), False, False, 0)
        srow2.pack_start(self.preset_combo, False, False, 0)
        ac.pack_start(srow2, False, False, 0)
        sticker = Gtk.Button(label="+ Stiker")
        sticker.connect("clicked", self.add_sticker)
        srow = Gtk.Box(spacing=4)
        srow.pack_start(self.sticker_combo, False, False, 0)
        srow.pack_start(sticker, False, False, 0)
        ac.pack_start(srow, False, False, 0)

        trp = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.left.append_page(trp, Gtk.Label(label="Transisi"))
        trp.pack_start(Gtk.Label(label="Fade antarklip (detik)"), False, False, 6)
        self.spin_xfade = Gtk.SpinButton.new_with_range(0, 5, 0.1)
        self.spin_xfade.set_digits(2)
        self.spin_xfade.set_value(0.4)
        self.spin_xfade.connect("value-changed", self.on_xfade_change)
        trp.pack_start(self.spin_xfade, False, False, 0)
        self.trans_combo = Gtk.ComboBoxText()
        for name in ("Fade", "Wipe kiri", "Wipe kanan", "Geser kiri", "Geser kanan"):
            self.trans_combo.append_text(name)
        self.trans_combo.set_active(0)
        self.trans_combo.connect("changed", self.on_transition)
        trp.pack_start(self.trans_combo, False, False, 0)

        ovp = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.left.append_page(ovp, Gtk.Label(label="Overlay"))
        ovrow = Gtk.Box(spacing=4)
        ovp.pack_start(ovrow, False, False, 0)
        pip = Gtk.Button(label="+ PiP video")
        pip.connect("clicked", self.add_overlay)
        ovrow.pack_start(pip, False, False, 0)
        aud = Gtk.Button(label="+ Audio trek")
        aud.connect("clicked", self.add_audio_track)
        ovrow.pack_start(aud, False, False, 0)
        png = Gtk.Button(label="+ Stiker PNG")
        png.connect("clicked", self.add_png_sticker)
        ovrow.pack_start(png, False, False, 0)
        self.ostore = Gtk.ListStore(int, str, str, str)
        self.otree = Gtk.TreeView(model=self.ostore)
        for i, title in enumerate(("No", "PiP", "Mulai", "Akhir")):
            self.otree.append_column(Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=i))
        self.otree.get_selection().connect("changed", self.on_select_overlay)
        osc = Gtk.ScrolledWindow()
        osc.add(self.otree)
        osc.set_min_content_height(70)
        ovp.pack_start(osc, False, False, 0)
        self.astore = Gtk.ListStore(int, str, str, str)
        self.atree = Gtk.TreeView(model=self.astore)
        for i, title in enumerate(("No", "Audio", "Mulai", "Akhir")):
            self.atree.append_column(Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=i))
        self.atree.get_selection().connect("changed", self.on_select_audio)
        asc = Gtk.ScrolledWindow()
        asc.add(self.atree)
        asc.set_min_content_height(70)
        ovp.pack_start(asc, False, False, 0)
        og = Gtk.Grid(column_spacing=4, row_spacing=4)
        og.set_border_width(4)
        ovp.pack_start(og, False, False, 0)
        self.spin_ox = Gtk.SpinButton.new_with_range(-600, 1600, 5)
        self.spin_oy = Gtk.SpinButton.new_with_range(-400, 1000, 5)
        self.spin_ox.set_value(0)
        self.spin_oy.set_value(0)
        self.spin_oscale = Gtk.SpinButton.new_with_range(0.05, 1, 0.05)
        self.spin_oscale.set_value(0.3)
        self.spin_opacity = Gtk.SpinButton.new_with_range(0, 1, 0.05)
        self.spin_opacity.set_value(1)
        self.spin_avol = Gtk.SpinButton.new_with_range(0, 2, 0.05)
        self.spin_avol.set_value(1)
        self.chk_norm_audio = Gtk.CheckButton(label="Normalisasi trek ini")
        self.chk_norm_audio.connect("toggled", self.on_audio_prop)
        for row, (lab, w) in enumerate((("X", self.spin_ox), ("Y", self.spin_oy),
                                        ("Skala", self.spin_oscale),
                                        ("Opak", self.spin_opacity),
                                        ("Vol audio", self.spin_avol))):
            og.attach(Gtk.Label(label=lab), 0, row, 1, 1)
            og.attach(w, 1, row, 1, 1)
        og.attach(self.chk_norm_audio, 0, 5, 2, 1)
        self.chk_outline = Gtk.CheckButton(label="Outline teks")
        self.chk_outline.connect("toggled", self.on_text_prop)
        tp.pack_start(self.chk_outline, False, False, 0)
        self.chk_safe = Gtk.CheckButton(label="Posisi aman")
        self.chk_safe.connect("toggled", self.on_text_prop)
        tp.pack_start(self.chk_safe, False, False, 0)
        self.chk_chroma = Gtk.CheckButton(label="Chroma key hijau (PiP)")
        self.chk_chroma.connect("toggled", self.on_overlay_prop)
        self.ease_combo = Gtk.ComboBoxText()
        for v in ("Linear", "Smooth", "Elastic"):
            self.ease_combo.append_text(v)
        self.ease_combo.set_active(0)
        og.attach(Gtk.Label(label="Easing"), 0, 9, 1, 1)
        og.attach(self.ease_combo, 1, 9, 1, 1)
        obj = Gtk.Button(label="Track objek (bbox X/Y + W/H)")
        obj.connect("clicked", self.track_object)
        og.attach(obj, 0, 10, 2, 1)
        nobg = Gtk.Button(label="Hapus latar video PiP (AI)")
        nobg.connect("clicked", self.remove_bg_overlay)
        og.attach(nobg, 0, 11, 2, 1)
        self.chk_rembg = Gtk.CheckButton(label="Hapus latar AI untuk stiker PNG")
        og.attach(self.chk_rembg, 0, 7, 2, 1)
        track = Gtk.Button(label="Track titik ke keyframe")
        track.connect("clicked", self.track_point)
        og.attach(track, 0, 8, 2, 1)
        og.attach(self.chk_chroma, 0, 6, 2, 1)
        for w in (self.spin_ox, self.spin_oy, self.spin_oscale, self.spin_opacity):
            w.connect("value-changed", self.on_overlay_prop)
        self.spin_avol.connect("value-changed", self.on_audio_prop)
        krow = Gtk.Box(spacing=4)
        ovp.pack_start(krow, False, False, 0)
        addk = Gtk.Button(label="+ Keyframe di playhead")
        addk.connect("clicked", self.add_keyframe)
        krow.pack_start(addk, False, False, 0)
        rmk = Gtk.Button(label="Hapus keyframe")
        rmk.connect("clicked", self.remove_keyframe)
        krow.pack_start(rmk, False, False, 0)
        self.kstore = Gtk.ListStore(int, str, str, str, str, str)
        self.ktree = Gtk.TreeView(model=self.kstore)
        for i, title in enumerate(("No", "t", "X", "Y", "Skala", "Opak")):
            self.ktree.append_column(Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=i))
        ksc = Gtk.ScrolledWindow()
        ksc.add(self.ktree)
        ksc.set_min_content_height(70)
        ovp.pack_start(ksc, False, False, 0)

        center = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        work.pack_start(center, True, True, 0)
        self.preview = Gtk.Overlay()
        self.preview.get_style_context().add_class("preview")
        center.pack_start(self.preview, True, True, 0)
        self.text_handle = Gtk.EventBox()
        lbl = Gtk.Label(label="Teks (geser)")
        lbl.get_style_context().add_class("text-handle")
        self.text_handle.add(lbl)
        self.text_handle.set_halign(Gtk.Align.CENTER)
        self.text_handle.set_valign(Gtk.Align.END)
        self.text_handle.set_margin_bottom(24)
        self.text_handle.add_events(Gdk.EventMask.BUTTON_PRESS_MASK
                                    | Gdk.EventMask.POINTER_MOTION_MASK)
        self.text_handle.connect("button-press-event", self.on_preview_text_drag)
        self.text_handle.connect("motion-notify-event", self.on_preview_text_drag)
        self.preview.add_overlay(self.text_handle)
        self.text_handle.hide()
        self.scrub = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 0.01)
        self.scrub.set_sensitive(False)
        self.scrub.connect("value-changed", self.on_scrub)
        center.pack_start(self.scrub, False, False, 0)
        self.status = Gtk.Label(label="Siap")
        self.status.set_line_wrap(True)
        center.pack_start(self.status, False, False, 0)
        cbar = Gtk.Box(spacing=6)
        cbar.set_border_width(6)
        center.pack_start(cbar, False, False, 0)
        self.chk_rt_effects = Gtk.CheckButton(label="Efek")
        cbar.pack_start(self.chk_rt_effects, False, False, 0)
        for label, fn in (("Putar", self.preview_clip), ("Stop", self.stop),
                          ("Live FX", self.preview_live),
                          ("Realtime", self.preview_realtime),
                          ("Preview penuh", self.preview_all)):
            b = Gtk.Button(label=label)
            b.connect("clicked", fn)
            cbar.pack_start(b, False, False, 0)
        self.timecode = Gtk.Label(label="00:00.00")
        cbar.pack_start(self.timecode, False, False, 0)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        right.set_size_request(260, -1)
        right.set_border_width(8)
        right_scroll = Gtk.ScrolledWindow()
        right_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        right_scroll.add(right)
        right_scroll.set_min_content_height(180)
        work.pack_start(right_scroll, False, False, 0)
        right.pack_start(Gtk.Label(label="PROPERTIES"), False, False, 0)
        self.prop_name = Gtk.Label(label="Tidak ada klip dipilih")
        self.prop_name.set_line_wrap(True)
        right.pack_start(self.prop_name, False, False, 0)
        grid = Gtk.Grid(column_spacing=6, row_spacing=5)
        right.pack_start(grid, False, False, 0)
        self.spin_in = Gtk.SpinButton.new_with_range(0, 99999, 0.1)
        self.spin_out = Gtk.SpinButton.new_with_range(0, 99999, 0.1)
        self.spin_split = Gtk.SpinButton.new_with_range(0.1, 99999, 0.1)
        for spin in (self.spin_in, self.spin_out, self.spin_split):
            spin.set_digits(2)
        self.spin_in.connect("value-changed", self.on_cut_change)
        self.spin_out.connect("value-changed", self.on_cut_change)
        for row, (lab, widget) in enumerate((("In", self.spin_in), ("Out", self.spin_out),
                                             ("Split di", self.spin_split))):
            grid.attach(Gtk.Label(label=lab), 0, row, 1, 1)
            grid.attach(widget, 1, row, 1, 1)
        acts = Gtk.Box(spacing=4)
        right.pack_start(acts, False, False, 0)
        for label, fn in (("Split", self.split_clip), ("Hapus", self.remove_clip),
                          ("Naik", self.move_up), ("Turun", self.move_down)):
            b = Gtk.Button(label=label)
            b.connect("clicked", fn)
            acts.pack_start(b, False, False, 0)
        acts2 = Gtk.Box(spacing=4)
        right.pack_start(acts2, False, False, 0)
        for label, fn in (("Duplikat", self.duplicate_clip), ("Salin", self.copy_clip),
                          ("Tempel", self.paste_clip), ("Hapus rapih", self.ripple_delete)):
            b = Gtk.Button(label=label)
            b.connect("clicked", fn)
            acts2.pack_start(b, False, False, 0)
        cg = Gtk.Grid(column_spacing=6, row_spacing=5)
        right.pack_start(cg, False, False, 0)
        self.spin_speed = Gtk.SpinButton.new_with_range(0.25, 4, 0.05)
        self.spin_speed.set_digits(2)
        self.spin_speed.set_value(1)
        self.filter_combo = Gtk.ComboBoxText()
        for name in COLOR_FILTERS:
            self.filter_combo.append_text(name)
        self.filter_combo.set_active(0)
        self.spin_fade_in = Gtk.SpinButton.new_with_range(0, 5, 0.1)
        self.spin_fade_out = Gtk.SpinButton.new_with_range(0, 5, 0.1)
        self.spin_cvol = Gtk.SpinButton.new_with_range(0, 2, 0.05)
        self.spin_cvol.set_value(1)
        self.rot_combo = Gtk.ComboBoxText()
        for r in ("0", "90", "180", "270"):
            self.rot_combo.append_text(r)
        self.rot_combo.set_active(0)
        self.flip_combo = Gtk.ComboBoxText()
        for f in ("Tidak", "Horizontal", "Vertikal"):
            self.flip_combo.append_text(f)
        self.flip_combo.set_active(0)
        self.spin_crop = Gtk.SpinButton.new_with_range(0.2, 1, 0.05)
        self.spin_crop.set_value(1)
        self.chk_stab = Gtk.CheckButton(label="Stabilisasi")
        self.chk_vidstab = Gtk.CheckButton(label="Vidstab 2-pass")
        self.btn_lut = Gtk.Button(label="Muat LUT .cube")
        self.btn_lut.connect("clicked", self.load_lut)
        self.curves_combo = Gtk.ComboBoxText()
        for c in CURVES:
            self.curves_combo.append_text(c)
        self.curves_combo.set_active(0)
        self.curves_combo.connect("changed", self.on_clip_prop)
        self.chk_denoise = Gtk.CheckButton(label="Denoise audio")
        self.chk_denoise.connect("toggled", self.on_clip_prop)
        self.chk_dereverb = Gtk.CheckButton(label="De-reverb (approx)")
        self.chk_dereverb.connect("toggled", self.on_clip_prop)
        self.spin_pan = Gtk.SpinButton.new_with_range(-1, 1, 0.1)
        self.spin_pan.set_digits(2)
        self.spin_crf = Gtk.SpinButton.new_with_range(0, 51, 1)
        self.spin_crf.set_value(23)
        self.spin_bitrate = Gtk.SpinButton.new_with_range(0, 20000, 100)
        self.spin_bw = Gtk.SpinButton.new_with_range(10, 1000, 10)
        self.spin_bh = Gtk.SpinButton.new_with_range(10, 1000, 10)
        self.btn_color_kf = Gtk.Button(label="+ Keyframe warna")
        self.btn_color_kf.connect("clicked", self.add_color_keyframe)
        self.bbox_entry = Gtk.Entry()
        self.bbox_entry.set_text("0,30,30,30;10,30,30,30")
        self.btn_multi_track = Gtk.Button(label="Track banyak objek")
        self.btn_multi_track.connect("clicked", self.track_many_objects)
        self.size_combo = Gtk.ComboBoxText()
        for name in ("1280x720", "1920x1080", "1080x1920", "1080x1080"):
            self.size_combo.append_text(name)
        self.size_combo.set_active(0)
        for row, (lab, w) in enumerate((("Kecepatan", self.spin_speed),
                                        ("Filter", self.filter_combo),
                                        ("Fade in", self.spin_fade_in),
                                        ("Fade out", self.spin_fade_out),
                                        ("Volume klip", self.spin_cvol),
                                        ("Rotasi", self.rot_combo),
                                        ("Flip", self.flip_combo),
                                        ("Crop", self.spin_crop),
                                        ("Resolusi", self.size_combo))):
            cg.attach(Gtk.Label(label=lab), 0, row, 1, 1)
            cg.attach(w, 1, row, 1, 1)
        cg.attach(self.chk_stab, 0, 8, 2, 1)
        cg.attach(self.chk_vidstab, 0, 9, 2, 1)
        cg.attach(self.btn_lut, 0, 10, 2, 1)
        cg.attach(self.curves_combo, 0, 11, 2, 1)
        cg.attach(self.chk_denoise, 0, 12, 2, 1)
        for row, (lab, w) in enumerate((("De-reverb", self.chk_dereverb),
                                        ("Pan", self.spin_pan),
                                        ("CRF", self.spin_crf),
                                        ("Bitrate kb/s", self.spin_bitrate),
                                        ("BBox W", self.spin_bw),
                                        ("BBox H", self.spin_bh))):
            cg.attach(Gtk.Label(label=lab), 0, 13 + row, 1, 1)
            cg.attach(w, 1, 13 + row, 1, 1)
        cg.attach(self.btn_color_kf, 0, 19, 2, 1)
        cg.attach(self.bbox_entry, 0, 20, 2, 1)
        cg.attach(self.btn_multi_track, 0, 21, 2, 1)
        self.chk_vidstab.connect("toggled", self.on_clip_prop)
        for w in (self.spin_speed, self.spin_fade_in, self.spin_fade_out,
                  self.spin_cvol, self.spin_crop):
            w.connect("value-changed", self.on_clip_prop)
        for w in (self.filter_combo, self.rot_combo, self.flip_combo):
            w.connect("changed", self.on_clip_prop)
        self.chk_stab.connect("toggled", self.on_clip_prop)
        self.size_combo.connect("changed", self.on_size)
        right.pack_start(Gtk.Label(label="PROYEK"), False, False, 10)
        self.proj_info = Gtk.Label(label="0 klip")
        self.proj_info.set_line_wrap(True)
        right.pack_start(self.proj_info, False, False, 0)
        self.template_combo = Gtk.ComboBoxText()
        for t in ("Standar", "Vertikal 9:16", "Kotak 1:1"):
            self.template_combo.append_text(t)
        self.template_combo.set_active(0)
        self.template_combo.connect("changed", self.on_template)
        right.pack_start(Gtk.Label(label="Template"), False, False, 0)
        right.pack_start(self.template_combo, False, False, 0)
        self.fmt_combo = Gtk.ComboBoxText()
        for f in ("MP4", "WebM", "GIF", "MP3"):
            self.fmt_combo.append_text(f)
        self.fmt_combo.set_active(0)
        right.pack_start(Gtk.Label(label="Format ekspor"), False, False, 0)
        right.pack_start(self.fmt_combo, False, False, 0)
        self.chk_hdr = Gtk.CheckButton(label="HDR tone-map (HEVC 10-bit)")
        right.pack_start(self.chk_hdr, False, False, 0)
        self.chk_proxy = Gtk.CheckButton(label="Proxy 640x360 saat preview")
        right.pack_start(self.chk_proxy, False, False, 0)
        self.chk_gpu = Gtk.CheckButton(label="GPU VAAPI")
        self.chk_gpu.set_sensitive(False)
        self.chk_gpu.set_tooltip_text(
            "GPU dinonaktifkan: libva pada ffmpeg bundle tidak cocok")
        right.pack_start(self.chk_gpu, False, False, 0)

        bottom = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        main.pack_start(bottom, False, False, 0)
        tbar = Gtk.Box(spacing=4)
        tbar.set_border_width(4)
        bottom.pack_start(tbar, False, False, 0)
        for label, fn in (("Putar", self.preview_clip), ("Stop", self.stop),
                          ("Split", self.split_clip), ("Hapus", self.remove_clip)):
            b = Gtk.Button(label=label)
            b.connect("clicked", fn)
            tbar.pack_start(b, False, False, 0)
        minus = Gtk.Button(label="Zoom -")
        minus.connect("clicked", lambda *_: self.set_zoom(0.8))
        plus = Gtk.Button(label="Zoom +")
        plus.connect("clicked", lambda *_: self.set_zoom(1.25))
        tbar.pack_start(minus, False, False, 0)
        tbar.pack_start(plus, False, False, 0)
        self.prog = Gtk.ProgressBar()
        self.prog.set_size_request(150, -1)
        self.prog_label = Gtk.Label(label="")
        tbar.pack_start(self.prog_label, False, False, 0)
        self.cancel_btn = Gtk.Button(label="Batal")
        self.cancel_btn.set_sensitive(False)
        self.cancel_btn.connect("clicked", self.cancel_render)
        tbar.pack_start(self.prog, False, False, 0)
        tbar.pack_start(self.cancel_btn, False, False, 0)
        self.timeline = Timeline(self)
        ts = Gtk.ScrolledWindow()
        ts.add(self.timeline)
        ts.set_min_content_height(166)
        bottom.pack_start(ts, True, True, 0)
        self.win.show_all()
        boot = PROJECT_FILE if os.path.isfile(PROJECT_FILE) else PROJECT_FILE + ".1"
        if os.path.isfile(boot):
            try:
                self.open_project(boot, quiet=True)
                if boot != PROJECT_FILE:
                    self.status.set_text(f"Dipulihkan dari {boot}")
            except Exception:
                pass

    def set_zoom(self, factor):
        self.timeline.zoom = max(10, min(300, self.timeline.zoom * factor))
        self.timeline.queue_draw()

    def total_duration(self):
        return sum(clip_duration(c) for c in self.clips)

    def current_text(self):
        model, it = self.ttree.get_selection().get_selected()
        if it is None:
            return None
        idx = model.get_value(it, 0)
        return self.texts[idx] if 0 <= idx < len(self.texts) else None

    def set_text_widgets(self, t):
        self._selecting_text = True
        font = t.get("font", "DejaVu Sans")
        self.font_combo.set_active(list(FONTS).index(font) if font in FONTS else 0)
        self.spin_tsize.set_value(int(t.get("size", 44)))
        rgba = Gdk.RGBA()
        rgba.parse(t.get("color", "#ffffff"))
        self.color_btn.set_rgba(rgba)
        anims = ("Tidak ada", "Fade", "Geser")
        anim = t.get("anim", "") or "Tidak ada"
        self.anim_combo.set_active(anims.index(anim) if anim in anims else 0)
        self.spin_animdur.set_value(float(t.get("anim_dur", 0.5)))
        self.spin_xoff.set_value(float(t.get("xoff", 0)))
        self.spin_yoff.set_value(float(t.get("yoff", 0)))
        self.chk_outline.set_active(bool(t.get("outline")))
        self.chk_safe.set_active(bool(t.get("safe")))
        presets = ("Biasa", "Pop", "Bounce")
        preset = t.get("preset", "") or "Biasa"
        self.preset_combo.set_active(presets.index(preset)
                                     if preset in presets else 0)
        self._selecting_text = False

    def on_text_select(self, *_):
        if self._selecting_text:
            return
        t = self.current_text()
        if t:
            self.set_text_widgets(t)

    def text_props(self):
        rgba = self.color_btn.get_rgba()
        color = "#%02x%02x%02x" % (round(rgba.red * 255),
                                   round(rgba.green * 255),
                                   round(rgba.blue * 255))
        anim = self.anim_combo.get_active_text()
        return {"font": self.font_combo.get_active_text() or "DejaVu Sans",
                "size": int(self.spin_tsize.get_value()), "color": color,
                "anim": "" if anim in (None, "Tidak ada") else anim,
                "anim_dur": self.spin_animdur.get_value(),
                "xoff": self.spin_xoff.get_value(),
                "yoff": self.spin_yoff.get_value(),
                "outline": self.chk_outline.get_active(),
                "safe": self.chk_safe.get_active(),
                "preset": ("" if self.preset_combo.get_active_text() in
                           (None, "Biasa") else self.preset_combo.get_active_text())}

    def on_text_prop(self, *_):
        if self._selecting_text:
            return
        t = self.current_text()
        if t:
            self.push_undo()
            t.update(self.text_props())
            self.refresh()

    def on_preview_text_drag(self, widget, ev):
        t = self.current_text()
        w, h = self.preview.get_allocated_width(), self.preview.get_allocated_height()
        if not t or w <= 0 or h <= 0:
            return True
        px, py = self.preview.translate_coordinates(widget, ev.x, ev.y)
        self._cut_undo()
        t["xoff"] = max(-600, min(600, px / w * 1280 - 640))
        t["yoff"] = max(-340, min(340, py / h * 720 - 360))
        self.set_text_widgets(t)
        self.pos_area.queue_draw()
        self.refresh()
        return True

    def on_pos_draw(self, area, cr):
        w, h = area.get_allocated_width(), area.get_allocated_height()
        cr.set_source_rgb(0.06, 0.06, 0.07)
        cr.rectangle(0, 0, w, h)
        cr.fill()
        cr.set_source_rgb(0.35, 0.35, 0.40)
        cr.rectangle(0.5, 0.5, w - 1, h - 1)
        cr.stroke()
        t = self.current_text() or {}
        x = w / 2 + float(t.get("xoff", 0)) / 1280 * w
        y = h / 2 + float(t.get("yoff", 0)) / 720 * h
        cr.set_source_rgb(1.0, 0.72, 0.22)
        cr.arc(min(w, max(0, x)), min(h, max(0, y)), 4, 0, 6.283)
        cr.fill()

    def on_pos_press(self, area, ev):
        t = self.current_text()
        if not t:
            return True
        w, h = area.get_allocated_width(), area.get_allocated_height()
        self._cut_undo()
        t["xoff"] = max(-600, min(600, ev.x / w * 1280 - 640))
        t["yoff"] = max(-340, min(340, ev.y / h * 720 - 360))
        self.set_text_widgets(t)
        self.pos_area.queue_draw()
        self.refresh()
        return True

    def selected_overlay(self):
        model, it = self.otree.get_selection().get_selected()
        if it is None:
            return None
        i = model.get_value(it, 0)
        return i if 0 <= i < len(self.overlays) else None

    def selected_audio(self):
        model, it = self.atree.get_selection().get_selected()
        if it is None:
            return None
        i = model.get_value(it, 0)
        return i if 0 <= i < len(self.audios) else None

    def on_select_overlay(self, *_):
        if self._busy:
            return
        i = self.selected_overlay()
        if i is None:
            return
        o = self.overlays[i]
        self._busy = True
        self.spin_ox.set_value(float(o.get("x", 20)))
        self.spin_oy.set_value(float(o.get("y", 20)))
        self.spin_oscale.set_value(float(o.get("scale", 0.3)))
        self.spin_opacity.set_value(float(o.get("opacity", 1)))
        self.chk_chroma.set_active(bool(o.get("chroma")))
        self._busy = False
        self.refresh_keys()

    def on_select_audio(self, *_):
        if self._busy:
            return
        i = self.selected_audio()
        if i is not None:
            self._busy = True
            self.spin_avol.set_value(float(self.audios[i].get("volume", 1)))
            self.chk_norm_audio.set_active(bool(self.audios[i].get("normalize")))
            self._busy = False

    def add_overlay(self, *_):
        d = Gtk.FileChooserDialog("Pilih video PiP", self.win, Gtk.FileChooserAction.OPEN,
                                  (Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                                   Gtk.STOCK_OPEN, Gtk.ResponseType.OK))
        if d.run() == Gtk.ResponseType.OK:
            path = d.get_filename()
            d.destroy()
            try:
                info = probe(path)
            except Exception as e:
                self.status.set_text(f"Gagal baca: {e}")
                return
            self.push_undo()
            start = self.timeline.playhead
            self.overlays.append({"path": path, "start": start, "end": start + 5,
                                  "x": 20, "y": 20, "scale": 0.3, "opacity": 1,
                                  "has_audio": info["has_audio"], "volume": 1})
            self.refresh()
            self.status.set_text("PiP ditambahkan di posisi playhead")
        else:
            d.destroy()

    def add_audio_track(self, *_):
        d = Gtk.FileChooserDialog("Pilih audio", self.win, Gtk.FileChooserAction.OPEN,
                                  (Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                                   Gtk.STOCK_OPEN, Gtk.ResponseType.OK))
        if d.run() == Gtk.ResponseType.OK:
            path = d.get_filename()
            d.destroy()
            self.push_undo()
            start = self.timeline.playhead
            self.audios.append({"path": path, "start": start,
                                "end": start + 5, "volume": 1})
            self.refresh()
            self.status.set_text("Trek audio ditambahkan")
        else:
            d.destroy()

    def on_overlay_prop(self, *_):
        if self._busy:
            return
        i = self.selected_overlay()
        if i is None:
            return
        self._cut_undo()
        o = self.overlays[i]
        o["x"], o["y"] = self.spin_ox.get_value(), self.spin_oy.get_value()
        o["scale"], o["opacity"] = (self.spin_oscale.get_value(),
                                    self.spin_opacity.get_value())
        o["chroma"] = "0x00FF00" if self.chk_chroma.get_active() else ""
        self.refresh()

    def on_audio_prop(self, *_):
        if self._busy:
            return
        i = self.selected_audio()
        if i is not None:
            self._cut_undo()
            self.audios[i]["volume"] = self.spin_avol.get_value()
            self.audios[i]["normalize"] = self.chk_norm_audio.get_active()
            self.refresh()

    def keyframe_target(self):
        i = self.selected_overlay()
        if i is not None:
            return self.overlays[i]
        model, it = self.ttree.get_selection().get_selected()
        if it is not None:
            idx = model.get_value(it, 0)
            if 0 <= idx < len(self.texts):
                return self.texts[idx]
        return None

    def refresh_keys(self):
        self.kstore.clear()
        target = self.keyframe_target()
        if target:
            for j, k in enumerate(target.get("keyframes", [])):
                self.kstore.append((j, f"{float(k['t']):.2f}",
                                    f"{float(k.get('x', 0)):.0f}",
                                    f"{float(k.get('y', 0)):.0f}",
                                    f"{float(k.get('scale', 1)):.2f}",
                                    f"{float(k.get('opacity', 1)):.2f}"))

    def add_keyframe(self, *_):
        target = self.keyframe_target()
        if target is None:
            self.status.set_text("Pilih PiP atau teks dulu")
            return
        self.push_undo()
        is_overlay = self.selected_overlay() is not None
        target.setdefault("keyframes", []).append({
            "t": self.timeline.playhead,
            "x": self.spin_ox.get_value() if is_overlay else target.get("xoff", 0),
            "y": self.spin_oy.get_value() if is_overlay else target.get("yoff", 0),
            "scale": self.spin_oscale.get_value() if is_overlay else 1,
            "opacity": self.spin_opacity.get_value() if is_overlay else 1,
            "ease": self.ease_combo.get_active_text() or "Linear",
        })
        self.refresh()
        self.status.set_text("Keyframe ditambahkan di playhead")

    def remove_keyframe(self, *_):
        target = self.keyframe_target()
        model, it = self.ktree.get_selection().get_selected()
        if target is None or it is None:
            return
        self.push_undo()
        target.get("keyframes", []).pop(model.get_value(it, 0))
        self.refresh()

    def export_srt(self, *_):
        items = [t for t in self.texts if t.get("caption")] or self.texts
        if not items:
            self.status.set_text("Belum ada caption untuk diekspor")
            return
        d = Gtk.FileChooserDialog("Simpan SRT", self.win, Gtk.FileChooserAction.SAVE,
                                  (Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                                   Gtk.STOCK_SAVE, Gtk.ResponseType.OK))
        d.set_current_name("caption.srt")
        if d.run() == Gtk.ResponseType.OK:
            path = d.get_filename()
            d.destroy()
            if not path.endswith(".srt"):
                path += ".srt"
            write_srt(items, path)
            self.status.set_text(f"SRT tersimpan: {path}")
        else:
            d.destroy()

    def auto_caption(self, *_):
        i = self.selected()
        if i is None:
            self.status.set_text("Pilih klip dulu untuk di-caption")
            return
        self.status.set_text("Mendengarkan audio klip...")
        threading.Thread(target=self._caption_thread, args=(i,), daemon=True).start()

    def _caption_thread(self, i):
        import caption
        langs = {0: None, 1: "id", 2: "en"}
        try:
            word_mode = self.cap_words.get_active()
            segs = caption.caption_clip(
                FF, self.clips[i]["path"],
                self.cap_model.get_active_text() or "tiny",
                langs.get(self.cap_lang.get_active()), word_mode)
            offset = sum(clip_duration(c) for c in self.clips[:i])
            speed = max(0.05, float(self.clips[i].get("speed", 1)))
            style = self.cap_style.get_active_text() or "Putih"
            rgba = self.color_btn.get_rgba()
            primary = ("#ffd400" if style == "Kuning" else
                       "#%02x%02x%02x" % (round(rgba.red * 255),
                                          round(rgba.green * 255),
                                          round(rgba.blue * 255)))
            items = []
            for si, s in enumerate(segs):
                units = ([{"text": w["word"], "start": w["start"],
                           "end": w["end"]} for w in s.get("words", [])]
                         if word_mode and s.get("words") else [s])
                for wi, u in enumerate(units):
                    color = ("#ffffff" if (style == "Bergantian" and wi % 2)
                             else primary)
                    items.append({
                        "text": u["text"], "start": offset + u["start"] / speed,
                        "duration": max(0.25 if word_mode else 0.4,
                                        (u["end"] - u["start"]) / speed),
                        "pos": "Bawah", "size": 36, "color": color,
                        "anim": "", "caption": True})
            GLib.idle_add(self._apply_captions, items)
        except Exception as e:
            GLib.idle_add(self.status.set_text, f"Gagal caption: {str(e)[:300]}")

    def _apply_captions(self, items):
        if not items:
            self.status.set_text("Tidak ada ucapan terdeteksi")
            return
        self.push_undo()
        self.texts.extend(items)
        self.refresh()
        self.status.set_text(f"{len(items)} caption ditambahkan")

    def on_transition(self, *_):
        if self._restoring:
            return
        idx = self.trans_combo.get_active()
        if 0 <= idx < len(TRANSITIONS):
            self.push_undo()
            self.transition = TRANSITIONS[idx]
            self.autosave()

    def on_size(self, *_):
        if self._restoring:
            return
        sizes = {0: (1280, 720), 1: (1920, 1080), 2: (1080, 1920),
                 3: (1080, 1080)}
        self.push_undo()
        self.size = sizes.get(self.size_combo.get_active(), (W, H))
        self.autosave()

    def on_clip_prop(self, *_):
        if self._busy or self.sel is None:
            return
        self._cut_undo()
        c = self.clips[self.sel]
        c["speed"] = max(0.25, min(4, self.spin_speed.get_value()))
        c["filter"] = self.filter_combo.get_active_text() or "Asli"
        c["fade_in"] = self.spin_fade_in.get_value()
        c["fade_out"] = self.spin_fade_out.get_value()
        c["volume"] = self.spin_cvol.get_value()
        c["rotate"] = int(self.rot_combo.get_active_text() or 0)
        flip = self.flip_combo.get_active_text()
        c["flip"] = ({"Horizontal": "h", "Vertikal": "v"}.get(flip, ""))
        c["crop"] = self.spin_crop.get_value()
        c["stabilize"] = self.chk_stab.get_active()
        c["vidstab"] = self.chk_vidstab.get_active()
        c["curves"] = self.curves_combo.get_active_text() or "Tidak ada"
        c["denoise"] = self.chk_denoise.get_active()
        c["dereverb"] = self.chk_dereverb.get_active()
        c["pan"] = self.spin_pan.get_value()
        self.refresh()

    def cancel_render(self, *_):
        if self._cancel:
            self._cancel.set()
            self.status.set_text("Membatalkan render...")

    def on_progress(self, frac):
        start = getattr(self, "prog_start", time.monotonic())
        GLib.idle_add(self.update_progress, frac, time.monotonic() - start)

    def update_progress(self, frac, elapsed):
        self.prog.set_fraction(frac)
        eta = elapsed / frac * (1 - frac) if frac > 0.01 else 0
        self.prog_label.set_text(f"{int(frac * 100)}% ~{eta:.0f}s")

    def finish_render(self, out, total):
        self.prog.set_fraction(1.0)
        self.prog_label.set_text("")
        self.cancel_btn.set_sensitive(False)
        self._cancel = None
        self.status.set_text(f"Selesai ({total:.1f}s): {out}")

    def render_failed(self, msg):
        self.prog.set_fraction(0.0)
        self.prog_label.set_text("")
        self.cancel_btn.set_sensitive(False)
        self._cancel = None
        self.status.set_text(f"Gagal: {msg}")

    def fit_screen(self, *_):
        screen = Gdk.Screen.get_default()
        self.win.resize(min(1360, screen.get_width() - 80),
                        min(820, screen.get_height() - 100))
        self.win.set_position(Gtk.WindowPosition.CENTER)

    def load_lut(self, *_):
        d = Gtk.FileChooserDialog("Pilih .cube", self.win, Gtk.FileChooserAction.OPEN,
                                  (Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                                   Gtk.STOCK_OPEN, Gtk.ResponseType.OK))
        if d.run() == Gtk.ResponseType.OK:
            path = d.get_filename()
            d.destroy()
            if self.sel is not None:
                self._cut_undo()
                self.clips[self.sel]["lut"] = path
                self.refresh()
                self.status.set_text(f"LUT: {os.path.basename(path)}")
        else:
            d.destroy()

    def show_recent(self, *_):
        path = RECENT_FILE
        recent = []
        if os.path.isfile(path):
            try:
                with open(path, encoding="utf-8") as fh:
                    recent = json.load(fh)
            except Exception:
                recent = []
        d = Gtk.Dialog(title="Proyek terakhir", parent=self.win,
                       buttons=(Gtk.STOCK_CLOSE, Gtk.ResponseType.CLOSE))
        store = Gtk.ListStore(str)
        for item in recent:
            store.append((item,))
        view = Gtk.TreeView(model=store)
        view.append_column(Gtk.TreeViewColumn("Berkas", Gtk.CellRendererText(), text=0))
        view.connect("row-activated", lambda *_: self._open_recent(view, store))
        sc = Gtk.ScrolledWindow()
        sc.add(view)
        sc.set_min_content_height(200)
        d.get_content_area().pack_start(sc, True, True, 0)
        d.show_all()
        d.run()
        d.destroy()

    def _open_recent(self, view, store):
        model, it = view.get_selection().get_selected()
        if it is not None:
            self.open_project(model.get_value(it, 0))

    def edit_shortcuts(self, *_):
        d = Gtk.Dialog(title="Ubah shortcut", parent=self.win,
                       buttons=(Gtk.STOCK_CLOSE, Gtk.ResponseType.CLOSE))
        grid = Gtk.Grid(column_spacing=6, row_spacing=4)
        entries = {}
        for row, action in enumerate(("split", "play", "delete", "copy",
                                      "paste", "duplicate")):
            grid.attach(Gtk.Label(label=action), 0, row, 1, 1)
            e = Gtk.Entry()
            e.set_text(self.shortcuts.get(action, ""))
            grid.attach(e, 1, row, 1, 1)
            entries[action] = e
        save = Gtk.Button(label="Simpan")
        def on_save(*_):
            for action, e in entries.items():
                self.shortcuts[action] = e.get_text().strip() or action
            with open(SHORTCUT_FILE, "w", encoding="utf-8") as fh:
                json.dump(self.shortcuts, fh)
        save.connect("clicked", on_save)
        grid.attach(save, 0, len(entries), 2, 1)
        d.get_content_area().pack_start(grid, True, True, 0)
        d.show_all()
        d.run()
        d.destroy()

    def template_menu(self, *_):
        os.makedirs(TEMPLATE_DIR, exist_ok=True)
        d = Gtk.Dialog(title="Template proyek", parent=self.win,
                       buttons=(Gtk.STOCK_CLOSE, Gtk.ResponseType.CLOSE))
        store = Gtk.ListStore(str)
        for name in sorted(os.listdir(TEMPLATE_DIR)):
            if name.endswith(".json"):
                store.append((name,))
        view = Gtk.TreeView(model=store)
        view.append_column(Gtk.TreeViewColumn("Template", Gtk.CellRendererText(), text=0))
        view.connect("row-activated", lambda *_: self._open_template(view, store))
        sc = Gtk.ScrolledWindow()
        sc.add(view)
        sc.set_min_content_height(180)
        d.get_content_area().pack_start(sc, True, True, 0)
        name_e = Gtk.Entry()
        name_e.set_text("template")
        d.get_content_area().pack_start(name_e, False, False, 0)
        sav = Gtk.Button(label="Simpan template ini")
        def on_save(*_):
            name = name_e.get_text().strip() or "template"
            with open(os.path.join(TEMPLATE_DIR, name + ".json"), "w",
                      encoding="utf-8") as fh:
                json.dump(self.state(), fh, ensure_ascii=False, indent=2)
        sav.connect("clicked", on_save)
        d.get_content_area().pack_start(sav, False, False, 0)
        d.show_all()
        d.run()
        d.destroy()

    def _open_template(self, view, store):
        model, it = view.get_selection().get_selected()
        if it is not None:
            self.open_project(os.path.join(TEMPLATE_DIR,
                                           model.get_value(it, 0)))

    def track_point(self, *_):
        i = self.selected_overlay()
        if i is None:
            self.status.set_text("Pilih PiP dulu untuk dilacak")
            return
        ov = self.overlays[i]
        try:
            keys = track_point_video(ov["path"], self.spin_ox.get_value(),
                                     self.spin_oy.get_value(),
                                     float(ov.get("start", 0)),
                                     float(ov.get("end", 3)))
            if not keys:
                self.status.set_text("Tidak ada frame yang bisa dilacak")
                return
            self.push_undo()
            ov["keyframes"] = keys
            self.refresh()
            self.status.set_text(f"{len(keys)} keyframe tracking dibuat")
        except Exception as e:
            self.status.set_text(f"Gagal tracking: {str(e)[:200]}")

    def add_color_keyframe(self, *_):
        if self.sel is None:
            self.status.set_text("Pilih klip dulu")
            return
        self.push_undo()
        c = self.clips[self.sel]
        c.setdefault("color_kfs", []).append({
            "t": self.timeline.playhead,
            "brightness": 0, "contrast": 1.1, "saturation": 1.1})
        self.refresh()
        self.status.set_text("Keyframe warna ditambahkan")

    def track_many_objects(self, *_):
        i = self.selected_overlay()
        if i is None:
            self.status.set_text("Pilih PiP dulu")
            return
        ov = self.overlays[i]
        boxes = []
        for part in self.bbox_entry.get_text().split(";"):
            try:
                boxes.append(tuple(int(v) for v in part.split(",")))
            except ValueError:
                continue
        if not boxes:
            self.status.set_text("Format bbox: x,y,w,h;x,y,w,h")
            return
        try:
            all_keys = track_objects_video(
                ov["path"], float(ov.get("start", 0)), boxes)
        except Exception as e:
            self.status.set_text(f"Gagal tracking: {str(e)[:200]}")
            return
        made = 0
        for keys in all_keys:
            if not keys:
                continue
            self.push_undo()
            self.overlays.append(dict(ov, keyframes=keys, preset=""))
            made += 1
        self.refresh()
        self.status.set_text(f"{made} objek dilacak")

    def track_object(self, *_):
        i = self.selected_overlay()
        if i is None:
            self.status.set_text("Pilih PiP dulu")
            return
        ov = self.overlays[i]
        try:
            keys = track_object_video(
                ov["path"], float(ov.get("start", 0)),
                (self.spin_ox.get_value(), self.spin_oy.get_value(),
                 self.spin_bw.get_value(), self.spin_bh.get_value()))
            if not keys:
                self.status.set_text("Objek tidak ditemukan")
                return
            self.push_undo()
            ov["keyframes"] = keys
            ov["preset"] = ""
            self.refresh()
            self.status.set_text(f"{len(keys)} keyframe objek dibuat")
        except Exception as e:
            self.status.set_text(f"Gagal tracking objek: {str(e)[:200]}")

    def remove_bg_overlay(self, *_):
        i = self.selected_overlay()
        if i is None:
            self.status.set_text("Pilih PiP dulu")
            return
        ov = self.overlays[i]
        self.status.set_text("Menghapus latar video (bisa lama)...")
        out = os.path.join(THUMB_DIR, "bgremoved.webm")
        try:
            _, count = remove_background_video(ov["path"], out, max_frames=45)
            self.push_undo()
            ov["path"] = out
            ov["chroma"] = ""
            self.refresh()
            self.status.set_text(f"Selesai, {count} frame diproses")
        except Exception as e:
            self.status.set_text(f"Gagal hapus latar: {str(e)[:200]}")

    def show_scopes(self, *_):
        if not self.clips:
            self.status.set_text("Tambahkan video dulu")
            return
        d = Gtk.Dialog(title="Scopes warna", parent=self.win,
                       buttons=(Gtk.STOCK_CLOSE, Gtk.ResponseType.CLOSE))
        with tempfile.TemporaryDirectory() as td:
            for path in make_scopes(self.clips[0]["path"], td):
                d.get_content_area().pack_start(
                    Gtk.Image.new_from_file(path), True, True, 0)
            d.show_all()
            d.run()
        d.destroy()

    def add_to_queue(self, *_):
        path = PROJECT_FILE
        q = QUEUE_FILE
        try:
            with open(q, encoding="utf-8") as fh:
                items = json.load(fh)
        except Exception:
            items = []
        if path not in items:
            items.append(path)
        with open(q, "w", encoding="utf-8") as fh:
            json.dump(items, fh)
        self.status.set_text("Proyek masuk antrean render")

    def run_queue(self, *_):
        q = QUEUE_FILE
        try:
            with open(q, encoding="utf-8") as fh:
                items = json.load(fh)
        except Exception:
            items = []
        if not items:
            self.status.set_text("Antrean kosong")
            return
        threading.Thread(target=self._batch_thread, args=(items,), daemon=True).start()
        with open(q, "w", encoding="utf-8") as fh:
            json.dump([], fh)

    def show_history(self, *_):
        d = Gtk.Dialog(title="Riwayat undo", parent=self.win,
                       buttons=(Gtk.STOCK_CLOSE, Gtk.ResponseType.CLOSE))
        store = Gtk.ListStore(int, str)
        view = Gtk.TreeView(model=store)
        for i, col in enumerate(("Langkah", "Aksi")):
            view.append_column(Gtk.TreeViewColumn(col, Gtk.CellRendererText(), text=i))
        for i, snap in enumerate(reversed(self.undo_stack)):
            store.append((i, snap.get("_label", "Perubahan")))
        sc = Gtk.ScrolledWindow()
        sc.add(view)
        sc.set_min_content_height(220)
        d.get_content_area().pack_start(sc, True, True, 0)
        back = Gtk.Button(label="Kembali ke langkah terpilih")
        def on_back(*_):
            model, it = view.get_selection().get_selected()
            if it is not None:
                for _ in range(model.get_value(it, 0) + 1):
                    self.undo()
        back.connect("clicked", on_back)
        d.get_content_area().pack_start(back, False, False, 0)
        d.show_all()
        d.run()
        d.destroy()

    def toggle_theme(self, *_):
        gs = Gtk.Settings.get_default()
        dark = gs.get_property("gtk-application-prefer-dark-theme")
        gs.set_property("gtk-application-prefer-dark-theme", not dark)
        self.autosave()

    def add_png_sticker(self, *_):
        d = Gtk.FileChooserDialog("Pilih PNG", self.win, Gtk.FileChooserAction.OPEN,
                                  (Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                                   Gtk.STOCK_OPEN, Gtk.ResponseType.OK))
        if d.run() == Gtk.ResponseType.OK:
            path = d.get_filename()
            d.destroy()
            if self.chk_rembg.get_active():
                try:
                    path = remove_background_image(path)
                except Exception as e:
                    self.status.set_text(f"Gagal hapus latar: {e}")
                    return
            self.push_undo()
            self.overlays.append({"path": path, "kind": "image",
                                  "start": self.timeline.playhead,
                                  "end": self.timeline.playhead + 3,
                                  "x": 500, "y": 250, "scale": 0.2,
                                  "opacity": 1, "has_audio": False})
            self.refresh()
            self.status.set_text("Stiker PNG ditambahkan")
        else:
            d.destroy()

    def batch_export(self, *_):
        d = Gtk.FileChooserDialog("Pilih proyek .json", self.win,
                                  Gtk.FileChooserAction.OPEN,
                                  (Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                                   Gtk.STOCK_OPEN, Gtk.ResponseType.OK))
        d.set_select_multiple(True)
        if d.run() == Gtk.ResponseType.OK:
            paths = d.get_filenames()
            d.destroy()
            threading.Thread(target=self._batch_thread, args=(paths,),
                             daemon=True).start()
        else:
            d.destroy()

    def _batch_thread(self, paths):
        made = []
        for proj in paths:
            try:
                with open(proj, encoding="utf-8") as fh:
                    data = json.load(fh)
                td = tempfile.mkdtemp(prefix="klip-batch-")
                clips = prepare_stabilization(data.get("clips", []), td)
                txt = os.path.join(td, "txt")
                os.makedirs(txt, exist_ok=True)
                args, total = build_plan(
                    clips, data.get("texts", []), data.get("music"),
                    data.get("music_vol", 0.35), data.get("xfade", 0.4), txt,
                    tuple(data.get("size", (W, H))), data.get("transition", "fade"),
                    tuple(data.get("music_fade", [0, 0])),
                    data.get("audios", []), data.get("overlays", []))
                out = os.path.splitext(proj)[0] + ".mp4"
                render(args, out)
                made.append(os.path.basename(out))
            except Exception as e:
                made.append(f"GAGAL {os.path.basename(proj)}: {str(e)[:80]}")
        GLib.idle_add(self.status.set_text, "Batch: " + ", ".join(made))

    def on_music_volume(self, s, *_):
        self._cut_undo()
        self.music_vol = s.get_value()
        self.autosave()

    def on_xfade_change(self, *_):
        if self._restoring:
            return
        self._cut_undo()
        self.autosave()

    def show_shortcuts(self, *_):
        d = Gtk.MessageDialog(self.win, 0, Gtk.MessageType.INFO,
                              Gtk.ButtonsType.OK, "Shortcut CutZone")
        d.set_markup(
            "<b>Space</b> putar/stop  |  <b>S</b> split  |  "
            "<b>Delete</b> hapus  |  <b>Shift+Delete</b> hapus rapih\n"
            "<b>←/→</b> pindah klip  |  <b>Ctrl+Z</b> undo  |  "
            "<b>Ctrl+Shift+Z</b> redo\n"
            "<b>Ctrl+C/V/D</b> salin/tempel/duplikat  |  "
            "<b>Ctrl+S/O</b> simpan/buka")
        d.run()
        d.destroy()

    def recover_project(self, *_):
        path = PROJECT_FILE + ".1"
        if not os.path.isfile(path):
            self.status.set_text("Tidak ada versi sebelumnya")
            return
        try:
            self.open_project(path)
            self.status.set_text(f"Dipulihkan dari {path}")
        except Exception as e:
            self.status.set_text(f"Gagal pulihkan: {e}")

    def add_sticker(self, *_):
        glyph = self.sticker_combo.get_active_text() or "★"
        self.push_undo()
        self.texts.append({"text": glyph, "start": self.timeline.playhead,
                           "duration": 3, "pos": "Tengah", "size": 80,
                           "color": "#ffd400", "anim": "", "caption": False,
                           "preset": ("" if self.preset_combo.get_active_text()
                                      in (None, "Biasa") else
                                      self.preset_combo.get_active_text())})
        self.refresh()
        self.status.set_text(f"Stiker {glyph} ditambahkan")

    def on_template(self, *_):
        if self._restoring:
            return
        mapping = {0: 0, 1: 2, 2: 3}
        self.size_combo.set_active(mapping.get(self.template_combo.get_active(), 0))
        self.autosave()

    def state(self):
        return {"clips": copy.deepcopy(self.clips),
                "texts": copy.deepcopy(self.texts),
                "audios": copy.deepcopy(self.audios),
                "overlays": copy.deepcopy(self.overlays),
                "music": self.music, "music_vol": self.music_vol,
                "xfade": self.spin_xfade.get_value(), "sel": self.sel,
                "size": list(self.size), "transition": self.transition,
                "cap_model": self.cap_model.get_active(),
                "cap_lang": self.cap_lang.get_active(),
                "cap_words": self.cap_words.get_active(),
                "cap_style": self.cap_style.get_active(),
                "music_fade": [self.spin_mfade_in.get_value(),
                               self.spin_mfade_out.get_value()],
                "normalize_music": self.chk_norm_music.get_active(),
                "template": self.template_combo.get_active(),
                "gpu": self.chk_gpu.get_active(),
                "fmt": self.fmt_combo.get_active(),
                "duck": self.chk_duck.get_active(),
                "theme": Gtk.Settings.get_default().get_property(
                    "gtk-application-prefer-dark-theme"),
                "proxy": self.chk_proxy.get_active(),
                "crf": self.spin_crf.get_value(),
                "bitrate": self.spin_bitrate.get_value(),
                "hdr": self.chk_hdr.get_active()}

    def load_state(self, data):
        self.clips = [c for c in data.get("clips", [])
                      if isinstance(c, dict) and os.path.isfile(c.get("path", ""))]
        self.texts = data.get("texts", [])
        self.audios = [a for a in data.get("audios", [])
                       if isinstance(a, dict) and os.path.isfile(a.get("path", ""))]
        self.overlays = [o for o in data.get("overlays", [])
                         if isinstance(o, dict) and os.path.isfile(o.get("path", ""))]
        self.music_vol = float(data.get("music_vol", 0.35))
        try:
            self.music_btn.set_filename(data.get("music") or "")
        except Exception:
            pass
        self.music = (data.get("music") if data.get("music")
                      and os.path.isfile(data["music"]) else None)
        self.vol.set_value(self.music_vol)
        self.spin_xfade.set_value(float(data.get("xfade", 0.4)))
        sz = data.get("size")
        if isinstance(sz, list) and len(sz) == 2:
            sizes = {(1280, 720): 0, (1920, 1080): 1, (1080, 1920): 2,
                     (1080, 1080): 3}
            self.size = tuple(int(v) for v in sz)
            self.size_combo.set_active(sizes.get(self.size, 0))
        trans = data.get("transition", "fade")
        self.transition = trans if trans in TRANSITIONS else "fade"
        self.trans_combo.set_active(TRANSITIONS.index(self.transition))
        if 0 <= int(data.get("cap_model", 0)) < 3:
            self.cap_model.set_active(int(data["cap_model"]))
        if 0 <= int(data.get("cap_lang", 0)) < 3:
            self.cap_lang.set_active(int(data["cap_lang"]))
        self.cap_words.set_active(bool(data.get("cap_words", False)))
        if 0 <= int(data.get("cap_style", 0)) < 3:
            self.cap_style.set_active(int(data["cap_style"]))
        fade = data.get("music_fade", [0, 0])
        self.spin_mfade_in.set_value(float(fade[0]))
        self.spin_mfade_out.set_value(float(fade[1]))
        self.chk_norm_music.set_active(bool(data.get("normalize_music", False)))
        if 0 <= int(data.get("template", 0)) < 3:
            self.template_combo.set_active(int(data["template"]))
        self.chk_gpu.set_active(bool(data.get("gpu", False))
                                and self.chk_gpu.get_sensitive())
        if 0 <= int(data.get("fmt", 0)) < 4:
            self.fmt_combo.set_active(int(data["fmt"]))
        self.chk_duck.set_active(bool(data.get("duck", False)))
        Gtk.Settings.get_default().set_property(
            "gtk-application-prefer-dark-theme",
            bool(data.get("theme", True)))
        self.chk_proxy.set_active(bool(data.get("proxy", False)))
        self.spin_crf.set_value(float(data.get("crf", 23)))
        self.spin_bitrate.set_value(float(data.get("bitrate", 0)))
        self.chk_hdr.set_active(bool(data.get("hdr", False)))
        self.sel = data.get("sel")
        self.refresh()
        if self.texts:
            self.ttree.get_selection().select_path(Gtk.TreePath.new_from_string("0"))

    def _remember(self, path):
        rec = RECENT_FILE
        try:
            with open(rec, encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            data = []
        data = [x for x in data if x != path]
        data.insert(0, path)
        with open(rec, "w", encoding="utf-8") as fh:
            json.dump(data[:10], fh)

    def save_project(self, path=None):
        path = path or PROJECT_FILE
        try:
            if os.path.isfile(path):
                for src_suffix, dst_suffix in ((".2", ".3"), (".1", ".2"),
                                               ("", ".1")):
                    src = path + src_suffix
                    if os.path.isfile(src):
                        shutil.copy2(src, path + dst_suffix)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(self.state(), fh, ensure_ascii=False, indent=2)
            self._remember(path)
            return True
        except OSError as e:
            self.status.set_text(f"Gagal simpan: {e}")
            return False

    def autosave(self):
        self.save_project()

    def open_project(self, path, quiet=False):
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data.get("clips", []), list):
            raise ValueError("format proyek salah")
        self.push_undo()
        self.load_state(data)
        self._remember(path)
        if not quiet:
            self.status.set_text(f"Proyek dibuka: {path}")
            self.autosave()

    def save_as(self, *_):
        d = Gtk.FileChooserDialog("Simpan proyek", self.win, Gtk.FileChooserAction.SAVE,
                                  (Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                                   Gtk.STOCK_SAVE, Gtk.ResponseType.OK))
        d.set_current_name("proyek.json")
        if d.run() == Gtk.ResponseType.OK:
            path = d.get_filename()
            d.destroy()
            if not path.endswith(".json"):
                path += ".json"
            if self.save_project(path):
                self.status.set_text(f"Proyek tersimpan: {path}")
        else:
            d.destroy()

    def open_as(self, *_):
        d = Gtk.FileChooserDialog("Buka proyek", self.win, Gtk.FileChooserAction.OPEN,
                                  (Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                                   Gtk.STOCK_OPEN, Gtk.ResponseType.OK))
        f = Gtk.FileFilter()
        f.set_name("Proyek CutZone")
        f.add_pattern("*.json")
        d.add_filter(f)
        if d.run() == Gtk.ResponseType.OK:
            path = d.get_filename()
            d.destroy()
            try:
                self.open_project(path)
            except Exception as e:
                self.status.set_text(f"Gagal buka: {e}")
        else:
            d.destroy()

    def push_undo(self):
        if self._restoring:
            return
        self.undo_stack.append(self.state())
        if len(self.undo_stack) > 50:
            self.undo_stack.pop(0)
        self.redo_stack.clear()

    def undo(self, *_):
        if not self.undo_stack:
            return
        self.redo_stack.append(self.state())
        self._restoring = True
        self.load_state(self.undo_stack.pop())
        self._restoring = False
        self.autosave()
        self.status.set_text("Undo")

    def redo(self, *_):
        if not self.redo_stack:
            return
        self.undo_stack.append(self.state())
        self._restoring = True
        self.load_state(self.redo_stack.pop())
        self._restoring = False
        self.autosave()
        self.status.set_text("Redo")

    def _cut_undo(self):
        if self._cut_undo_pending:
            return
        self.push_undo()
        self._cut_undo_pending = True
        GLib.timeout_add(700, self._clear_cut_undo)

    def _clear_cut_undo(self):
        self._cut_undo_pending = False
        return False

    def on_key(self, win, ev):
        focus = win.get_focus()
        typing = isinstance(focus, (Gtk.Entry, Gtk.SpinButton,
                                    Gtk.ComboBoxText, Gtk.TextView))
        ctrl = bool(ev.state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(ev.state & Gdk.ModifierType.SHIFT_MASK)
        k = ev.keyval
        if ctrl and k in (Gdk.KEY_z, Gdk.KEY_Z):
            (self.redo if shift else self.undo)()
            return True
        if ctrl and k in (Gdk.KEY_y, Gdk.KEY_Y):
            self.redo()
            return True
        if ctrl and k in (Gdk.KEY_s, Gdk.KEY_S):
            self.save_as()
            return True
        if ctrl and k in (Gdk.KEY_o, Gdk.KEY_O):
            self.open_as()
            return True
        if typing:
            return False
        key = lambda action: Gdk.keyval_from_name(self.shortcuts.get(action, action))
        if ctrl and k == key("copy"):
            self.copy_clip()
            return True
        if ctrl and k == key("paste"):
            self.paste_clip()
            return True
        if ctrl and k == key("duplicate"):
            self.duplicate_clip()
            return True
        if k == Gdk.KEY_Delete and shift:
            self.ripple_delete()
            return True
        if k == key("play"):
            (self.stop if self.playbin else self.preview_clip)()
            return True
        if k == key("split"):
            self.split_clip()
            return True
        if k == key("delete"):
            self.remove_clip()
            return True
        if k in (Gdk.KEY_Left, Gdk.KEY_Right) and self.clips:
            i = self.sel or 0
            step = -1 if k == Gdk.KEY_Left else 1
            self.select_clip(max(0, min(len(self.clips) - 1, i + step)))
            return True
        return False

    def selected(self):
        return self.sel

    def select_clip(self, i):
        self.sel = i if i is not None and 0 <= i < len(self.clips) else None
        if self.sel is not None:
            c = self.clips[self.sel]
            self._busy = True
            self.spin_in.set_value(c["start"])
            self.spin_out.set_value(c["end"])
            self.spin_split.set_value((c["start"] + c["end"]) / 2)
            filters = list(COLOR_FILTERS)
            filt = c.get("filter", "Asli")
            self.filter_combo.set_active(filters.index(filt) if filt in filters else 0)
            self.spin_speed.set_value(float(c.get("speed", 1)))
            self.spin_fade_in.set_value(float(c.get("fade_in", 0)))
            self.spin_fade_out.set_value(float(c.get("fade_out", 0)))
            self.spin_cvol.set_value(float(c.get("volume", 1)))
            rots = ("0", "90", "180", "270")
            rot = str(c.get("rotate", 0))
            self.rot_combo.set_active(rots.index(rot) if rot in rots else 0)
            flips = ("Tidak", "Horizontal", "Vertikal")
            flip = {"h": "Horizontal", "v": "Vertikal"}.get(c.get("flip", ""), "Tidak")
            self.flip_combo.set_active(flips.index(flip))
            self.spin_crop.set_value(float(c.get("crop", 1)))
            self.chk_stab.set_active(bool(c.get("stabilize")))
            self.chk_vidstab.set_active(bool(c.get("vidstab")))
            curves = c.get("curves", "Tidak ada")
            self.curves_combo.set_active(CURVES.index(curves)
                                         if curves in CURVES else 0)
            self.chk_denoise.set_active(bool(c.get("denoise")))
            self.chk_dereverb.set_active(bool(c.get("dereverb")))
            self.spin_pan.set_value(float(c.get("pan", 0)))
            self._busy = False
            self.prop_name.set_text(os.path.basename(c["path"]))
            self._selecting = True
            self.tree.get_selection().select_path(
                Gtk.TreePath.new_from_string(str(self.sel)))
            self._selecting = False
        else:
            self.prop_name.set_text("Tidak ada klip dipilih")
        self.timeline.queue_draw()

    def on_tree_select(self, *_):
        if self._selecting:
            return
        model, it = self.tree.get_selection().get_selected()
        if it is not None:
            self.select_clip(model.get_value(it, 0))

    def refresh(self):
        model, it = self.ttree.get_selection().get_selected()
        tsel = model.get_value(it, 0) if it is not None else None
        om, oi = self.otree.get_selection().get_selected()
        osel = om.get_value(oi, 0) if oi is not None else None
        am, ai = self.atree.get_selection().get_selected()
        asel = am.get_value(ai, 0) if ai is not None else None
        self.store.clear()
        for i, c in enumerate(self.clips):
            self.store.append((i, os.path.basename(c["path"]),
                               f"{c['start']:.2f}", f"{c['end']:.2f}",
                               f"{c['end'] - c['start']:.2f}"))
        self.tstore.clear()
        for j, t in enumerate(self.texts):
            self.tstore.append((j, t["text"], f"{t['start']:.2f}",
                                f"{t['duration']:.2f}"))
        if tsel is not None and tsel < len(self.texts):
            self._selecting_text = True
            self.ttree.get_selection().select_path(
                Gtk.TreePath.new_from_string(str(tsel)))
            self._selecting_text = False
        self.ostore.clear()
        for i, o in enumerate(self.overlays):
            self.ostore.append((i, os.path.basename(o["path"]),
                                f"{float(o.get('start', 0)):.2f}",
                                f"{float(o.get('end', 5)):.2f}"))
        self.astore.clear()
        for i, a in enumerate(self.audios):
            self.astore.append((i, os.path.basename(a["path"]),
                                f"{float(a.get('start', 0)):.2f}",
                                f"{float(a.get('end', 5)):.2f}"))
        for idx, tree, count in ((osel, self.otree, len(self.overlays)),
                                 (asel, self.atree, len(self.audios))):
            if idx is not None and idx < count:
                tree.get_selection().select_path(
                    Gtk.TreePath.new_from_string(str(idx)))
        self.refresh_keys()
        if self.text_handle is not None:
            self.text_handle.show() if self.current_text() else self.text_handle.hide()
        if len(self.clips) and (self.sel is None or self.sel >= len(self.clips)):
            self.sel = len(self.clips) - 1
        if not self.clips:
            self.sel = None
        self.proj_info.set_text(
            f"{len(self.clips)} klip | {self.total_duration():.1f} detik\n"
            f"Output: {self.size[0]}x{self.size[1]}, {FPS} fps\nH.264 / AAC")
        self.select_clip(self.sel)
        self.autosave()

    def on_cut_change(self, *_):
        if self._busy or self.sel is None:
            return
        self._cut_undo()
        c = self.clips[self.sel]
        c["start"] = max(0.0, min(self.spin_in.get_value(), c["end"] - 0.05))
        c["end"] = max(c["start"] + 0.05, self.spin_out.get_value())
        self.refresh()

    def add_video(self, *_):
        d = Gtk.FileChooserDialog("Pilih video", self.win, Gtk.FileChooserAction.OPEN,
                                  (Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                                   Gtk.STOCK_OPEN, Gtk.ResponseType.OK))
        d.set_select_multiple(True)
        f = Gtk.FileFilter()
        f.set_name("Video")
        for ext in ("*.mp4", "*.mkv", "*.mov", "*.webm", "*.avi", "*.m4v"):
            f.add_pattern(ext)
        d.add_filter(f)
        if d.run() == Gtk.ResponseType.OK:
            self.add_paths(d.get_filenames())
        d.destroy()

    def add_paths(self, paths):
        self.push_undo()
        for path in paths:
            try:
                p = probe(path)
            except Exception as e:
                self.status.set_text(f"Gagal baca {path}: {e}")
                continue
            if p["duration"] <= 0:
                continue
            self.clips.append({"path": path, "start": 0.0,
                               "end": p["duration"], "has_audio": p["has_audio"]})
        self.sel = len(self.clips) - 1 if self.clips else None
        self.refresh()
        self.status.set_text(f"{len(self.clips)} klip di timeline")

    def remove_clip(self, *_):
        if self.sel is not None:
            self.push_undo()
            self.clips.pop(self.sel)
            self.sel = None
            self.refresh()

    def move_up(self, *_):
        i = self.selected()
        if i and i > 0:
            self.push_undo()
            self.clips[i - 1], self.clips[i] = self.clips[i], self.clips[i - 1]
            self.sel = i - 1
            self.refresh()

    def move_down(self, *_):
        i = self.selected()
        if i is not None and i < len(self.clips) - 1:
            self.push_undo()
            self.clips[i + 1], self.clips[i] = self.clips[i], self.clips[i + 1]
            self.sel = i + 1
            self.refresh()

    def duplicate_clip(self, *_):
        i = self.selected()
        if i is None:
            return
        self.push_undo()
        self.clips.insert(i + 1, copy.deepcopy(self.clips[i]))
        self.sel = i + 1
        self.refresh()

    def copy_clip(self, *_):
        i = self.selected()
        if i is not None:
            self.clipboard = copy.deepcopy(self.clips[i])
            self.status.set_text("Klip disalin")

    def paste_clip(self, *_):
        if self.clipboard is None:
            return
        i = self.selected()
        pos = i + 1 if i is not None else 0
        self.push_undo()
        self.clips.insert(pos, copy.deepcopy(self.clipboard))
        self.sel = pos
        self.refresh()

    def ripple_delete(self, *_):
        i = self.selected()
        if i is None:
            return
        self.push_undo()
        gone = self.clips.pop(i)
        gap = clip_duration(gone)
        for c in self.clips[i:]:
            delta = gap * max(0.05, float(c.get("speed", 1)))
            c["start"] = max(0.0, c["start"] - delta)
            c["end"] = max(c["start"] + 0.05, c["end"] - delta)
        self.sel = (i if i < len(self.clips) else
                    (len(self.clips) - 1 if self.clips else None))
        self.refresh()
        self.status.set_text("Klip dihapus, sisa timeline dirapatkan")

    def split_clip(self, *_):
        i = self.selected()
        if i is None:
            return
        self.push_undo()
        c = self.clips[i]
        t = max(c["start"] + 0.05,
                min(self.spin_split.get_value(), c["end"] - 0.05))
        self.clips[i:i + 1] = [dict(c, end=t), dict(c, start=t)]
        self.sel = i
        self.refresh()
        self.status.set_text(f"Klip dipotong di {t:.2f} detik")

    def add_text(self, *_):
        if self.txt.get_text().strip():
            self.push_undo()
            item = {"text": self.txt.get_text(),
                    "start": self.spin_tstart.get_value(),
                    "duration": self.spin_tdur.get_value(),
                    "pos": self.pos.get_active_text()}
            item.update(self.text_props())
            self.texts.append(item)
            self.txt.set_text("")
            self.refresh()
            self._selecting_text = True
            self.ttree.get_selection().select_path(
                Gtk.TreePath.new_from_string(str(len(self.texts) - 1)))
            self._selecting_text = False

    def remove_text(self, *_):
        model, it = self.ttree.get_selection().get_selected()
        if it is not None:
            self.push_undo()
            self.texts.pop(model.get_value(it, 0))
            self.refresh()

    def on_music(self, btn):
        if btn.get_filename() != self.music:
            self.push_undo()
        self.music = btn.get_filename()
        self.timeline.queue_draw()

    def stop_live(self):
        if self.live_wid:
            GLib.source_remove(self.live_wid)
            self.live_wid = 0
        if self.live_proc:
            self.live_proc.terminate()
            self.live_proc = None
        if self.live_pipe:
            self.live_pipe.set_state(Gst.State.NULL)
            self.live_pipe = None
        self.live_src = None

    def preview_live(self, *_):
        if not self.clips:
            self.status.set_text("Tambahkan video dulu")
            return
        self.stop()
        td = tempfile.mkdtemp(prefix="klip-live-")
        txt = os.path.join(td, "txt")
        os.makedirs(txt, exist_ok=True)
        args, _ = build_plan(
            self.clips, self.texts, self.music, self.music_vol,
            self.spin_xfade.get_value(), txt, size=(320, 180),
            transition=self.transition,
            music_fade=(self.spin_mfade_in.get_value(),
                        self.spin_mfade_out.get_value()),
            audios=self.audios, overlays=self.overlays, crf=35)
        proc = subprocess.Popen(
            args + ["-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        pipe = Gst.Pipeline.new("livefx")
        src = Gst.ElementFactory.make("appsrc", "liveapp")
        src.set_property("caps", Gst.Caps.from_string(
            "video/x-raw,format=RGB,width=320,height=180,framerate=15/1"))
        conv = Gst.ElementFactory.make("videoconvert", "liveconv")
        sink = Gst.ElementFactory.make("gtksink", "livesink")
        pipe.add(src)
        pipe.add(conv)
        pipe.add(sink)
        src.link(conv)
        conv.link(sink)
        self.preview.add(sink.get_property("widget"))
        self.preview.show_all()
        pipe.set_state(Gst.State.PLAYING)
        self.live_proc, self.live_pipe, self.live_src = proc, pipe, src
        self.live_wid = GLib.io_add_watch(proc.stdout.fileno(), GLib.IO_IN,
                                         self._live_frame)
        self.status.set_text("Live FX: efek dirender langsung ke preview")

    def _live_frame(self, fd, cond):
        size = 320 * 180 * 3
        data = os.read(fd, size)
        if len(data) < size or self.live_src is None:
            return False
        buf = Gst.Buffer.new_allocate(None, len(data), None)
        buf.fill(0, data)
        self.live_src.emit("push-buffer", buf)
        return True

    def stop(self, *_):
        self.stop_live()
        self.rt_mode = False
        if self.playbin:
            self.playbin.set_state(Gst.State.NULL)
            self.playbin = None
        for child in list(self.preview.get_children()):
            if child is not self.text_handle:
                self.preview.remove(child)
        self.scrub.set_sensitive(False)

    def _start_playback(self, path, start, total):
        self.stop()
        self.preview_total = max(0.1, total)
        self.playbin = Gst.ElementFactory.make("playbin", "preview")
        self.sink = Gst.ElementFactory.make("gtksink", "sink")
        self.playbin.set_property("video-sink", self.sink)
        self.preview.add(self.sink.get_property("widget"))
        self.preview.show_all()
        self.playbin.set_property("uri", Gst.filename_to_uri(os.path.abspath(path)))
        self.playbin.set_state(Gst.State.PLAYING)
        self.timeline.playhead = start
        self.scrub.set_range(0, self.preview_total)
        self.scrubbing = True
        self.scrub.set_value(start)
        self.scrubbing = False
        self.scrub.set_sensitive(True)
        GLib.timeout_add(350, self._seek_preview,
                         {"bin": self.playbin, "at": start})
        GLib.timeout_add(300, self._watch_preview, total)

    def preview_realtime(self, *_):
        if self.chk_rt_effects.get_active():
            self.preview_all()
            return
        if not self.clips:
            self.status.set_text("Tambahkan video dulu")
            return
        self.rt_items = [(c["path"], c["start"], clip_duration(c))
                         for c in self.clips]
        self.rt_index = 0
        path, start, _ = self.rt_items[0]
        self._start_playback(path, start, self.rt_items[0][2])
        self.rt_mode = True
        self.preview_total = sum(item[2] for item in self.rt_items)
        self.scrub.set_range(0, self.preview_total)
        self.playbin.connect("about-to-finish", self.on_rt_next)
        self.status.set_text("Preview realtime (potongan saja, tanpa efek)")

    def on_rt_next(self, playbin):
        self.rt_index += 1
        if self.rt_index >= len(self.rt_items):
            return
        path, start, _ = self.rt_items[self.rt_index]
        playbin.set_property("uri", Gst.filename_to_uri(os.path.abspath(path)))
        GLib.timeout_add(200, self._seek_preview,
                         {"bin": playbin, "at": start})

    def preview_clip(self, *_):
        i = self.selected()
        if i is None:
            return
        c = self.clips[i]
        self.preview_all_file = None
        self._start_playback(c["path"], c["start"], clip_duration(c))

    def make_preview(self, td):
        txt = os.path.join(td, "txt")
        os.makedirs(txt, exist_ok=True)
        args, total = build_plan(
        self.clips, self.texts, self.music, self.music_vol,
        self.spin_xfade.get_value(), txt,
        size=((640, 360) if not self.chk_proxy.get_active() else self.size),
            transition=self.transition,
            music_fade=(self.spin_mfade_in.get_value(),
                        self.spin_mfade_out.get_value()),
            audios=self.audios, overlays=self.overlays,
            use_gpu=self.chk_gpu.get_active(),
            normalize_music=self.chk_norm_music.get_active(),
            duck_music=self.chk_duck.get_active(),
            crf=self.spin_crf.get_value(), bitrate=self.spin_bitrate.get_value(),
            hdr=self.chk_hdr.get_active())
        out = os.path.join(td, "preview.mp4")
        render(args, out)
        return out, total

    def preview_all(self, *_):
        if not self.clips:
            self.status.set_text("Tambahkan video dulu")
            return
        self.status.set_text("Menyusun preview penuh...")
        threading.Thread(target=self._preview_all_thread, daemon=True).start()

    def _preview_all_thread(self):
        try:
            for old in self.preview_dirs:
                shutil.rmtree(old, ignore_errors=True)
            self.preview_dirs.clear()
            td = tempfile.mkdtemp(prefix="klip-preview-")
            path, total = self.make_preview(td)
            self.preview_dirs.append(td)
            GLib.idle_add(self._play_preview_all, path, total)
        except Exception as e:
            GLib.idle_add(self.status.set_text, f"Gagal preview: {str(e)[:300]}")

    def _play_preview_all(self, path, total):
        self.preview_all_file = path
        self._start_playback(path, 0, total)
        self.status.set_text("Preview penuh (hasil edit sementara)")

    def on_scrub(self, scale):
        if self.scrubbing or not self.playbin:
            return
        at = scale.get_value()
        self.timeline.playhead = at
        self.timeline.queue_draw()
        self.playbin.seek_simple(Gst.Format.TIME,
                                 Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
                                 int(at * Gst.SECOND))

    def _seek_preview(self, data):
        if self.playbin is data["bin"]:
            self.playbin.seek_simple(Gst.Format.TIME,
                                     Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
                                     int(data["at"] * Gst.SECOND))
        return False

    def _watch_preview(self, end):
        if not self.playbin:
            return False
        ok, pos = self.playbin.query_position(Gst.Format.TIME)
        if self.rt_mode:
            base = sum(item[2] for item in self.rt_items[:self.rt_index])
            sec = base + (pos / Gst.SECOND if ok else 0)
            self.timeline.playhead = sec
            self.timeline.queue_draw()
            self.scrubbing = True
            self.scrub.set_value(min(sec, self.preview_total))
            self.scrubbing = False
            self.timecode.set_text(f"{int(sec // 60):02d}:{sec % 60:05.2f}")
            return True
        if ok:
            sec = pos / Gst.SECOND
            self.timeline.playhead = sec
            self.timeline.queue_draw()
            self.scrubbing = True
            self.scrub.set_value(min(sec, self.preview_total))
            self.scrubbing = False
            self.timecode.set_text(f"{int(sec // 60):02d}:{sec % 60:05.2f}")
        if not ok or pos / Gst.SECOND >= end:
            self.stop()
            return False
        return True

    def export(self, *_):
        if not self.clips:
            self.status.set_text("Tambahkan video dulu")
            return
        d = Gtk.FileChooserDialog("Simpan MP4", self.win, Gtk.FileChooserAction.SAVE,
                                  (Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
                                   Gtk.STOCK_SAVE, Gtk.ResponseType.OK))
        ext = self.fmt_combo.get_active_text().lower()
        d.set_current_name("hasil." + ext)
        if d.run() == Gtk.ResponseType.OK:
            out = d.get_filename()
            d.destroy()
            self.status.set_text("Merender... bisa makan beberapa menit")
            self.prog_start = time.monotonic()
            threading.Thread(target=self._render, args=(out,), daemon=True).start()
        else:
            d.destroy()

    def _render(self, out):
        self._cancel = threading.Event()
        GLib.idle_add(self.prog.set_fraction, 0.0)
        GLib.idle_add(self.cancel_btn.set_sensitive, True)
        try:
            with tempfile.TemporaryDirectory(prefix="klip-txt-") as td:
                args, total = build_plan(
                    prepare_stabilization(self.clips, td), self.texts, self.music,
                    self.music_vol, self.spin_xfade.get_value(),
                    td, self.size, self.transition,
                    (self.spin_mfade_in.get_value(),
                     self.spin_mfade_out.get_value()),
                    self.audios, self.overlays, self.chk_gpu.get_active(),
                    self.chk_norm_music.get_active(),
                    self.fmt_combo.get_active_text().lower(),
                    self.chk_duck.get_active(),
                    self.spin_crf.get_value(), self.spin_bitrate.get_value(),
                    self.chk_hdr.get_active())
                render(args, out, duration=total, on_progress=self.on_progress,
                       cancel=self._cancel)
            GLib.idle_add(self.finish_render, out, total)
        except Exception as e:
            GLib.idle_add(self.render_failed, str(e)[:400])


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        Gst.init(None)
        App()
        Gtk.main()
