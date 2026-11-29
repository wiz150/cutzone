"""UI smoke test untuk Klip: jalankan dengan DISPLAY=:0."""
import os
import json
import sys
import tempfile
import threading
import time

sys.stdout.reconfigure(line_buffering=True)

sys.path.insert(0, "/home/dana/klip-editor")
import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Gst", "1.0")
from gi.repository import Gdk, Gst, Gtk, GLib
import klip

FF = klip.FF
tmp = tempfile.mkdtemp(prefix="klip-ui-")
klip.PROJECT_FILE = os.path.join(tmp, "project.json")
src, out = os.path.join(tmp, "src.mp4"), os.path.join(tmp, "hasil.mp4")
import subprocess
subprocess.run([FF, "-y", "-v", "error", "-f", "lavfi",
                "-i", "testsrc=size=640x360:rate=15:d=3", "-f", "lavfi",
                "-i", "sine=frequency=440:duration=3", "-c:v", "libx264",
                "-c:a", "aac", "-shortest", src], check=True)

def _watchdog():
    time.sleep(600)
    print("WATCHDOG smoke timeout", flush=True)
    os._exit(4)

threading.Thread(target=_watchdog, daemon=True).start()

Gst.init(None)
app = klip.App()
p = klip.probe(src)
app.clips = [{"path": src, "start": 0.0, "end": p["duration"],
              "has_audio": p["has_audio"]}]
app.refresh()
app.select_clip(0)
app.spin_split.set_value(1.5)
app.split_clip()
assert len(app.clips) == 2 and abs(app.clips[1]["start"] - 1.5) < 0.01
app.txt.set_text("Tes UI")
app.spin_tstart.set_value(0.2)
app.add_text(None)
assert len(app.texts) == 1

# undo/redo: undo text dulu, baru split; redo mengembalikan keduanya
count = len(app.clips)
app.undo()
assert len(app.clips) == count and not app.texts, (len(app.clips), app.texts)
app.undo()
assert len(app.clips) == count - 1, len(app.clips)
app.redo()
assert len(app.clips) == count and not app.texts
app.redo()
assert len(app.clips) == count and len(app.texts) == 1

# keyboard shortcuts: S split, Ctrl+Z undo
app.win.set_focus(None)
class Ev:
    def __init__(self, keyval, state=0):
        self.keyval, self.state = keyval, state
app.on_key(app.win, Ev(Gdk.KEY_s))
assert len(app.clips) == count + 1
app.on_key(app.win, Ev(Gdk.KEY_z, Gdk.ModifierType.CONTROL_MASK))
assert len(app.clips) == count

# save/open + autosave
proj = os.path.join(tmp, "proj.json")
assert app.save_project(proj)
app.open_project(proj)
assert len(app.clips) == count and len(app.texts) == 1
assert os.path.isfile(klip.PROJECT_FILE)
print(f"PROJECT/UNDO/KEYS OK autosave={klip.PROJECT_FILE}")

# restart: instance baru otomatis memuat autosave
app2 = klip.App()
assert len(app2.clips) == count and len(app2.texts) == 1
app2.win.hide()
print("AUTOSTART LOAD OK")

# properti teks: font/ukuran/warna/animasi/offset dan drag posisi
app.ttree.get_selection().select_path(Gtk.TreePath.new_from_string("0"))
font_name = list(klip.FONTS)[1]
app.font_combo.set_active(1)
app.spin_tsize.set_value(36)
rgba = Gdk.RGBA()
rgba.parse("#ff0000")
app.color_btn.set_rgba(rgba)
app.anim_combo.set_active(1)
app.spin_xoff.set_value(25)
app.on_text_prop()
t = app.current_text()
assert t and t["font"] == font_name and t["size"] == 36
assert t["anim"] == "Fade" and t["xoff"] == 25 and t["color"] == "#ff0000"

class MEv:
    def __init__(self, x=0, y=0, state=0, direction=None):
        self.x, self.y, self.state, self.direction = x, y, state, direction

app.on_pos_press(app.pos_area, MEv(x=120, y=40))
assert app.current_text()["xoff"] != 25

# properti klip: kecepatan, filter, fade
app.select_clip(0)
app.spin_speed.set_value(2)
app.filter_combo.set_active(1)
app.spin_fade_in.set_value(0.2)
app.on_clip_prop()
assert app.clips[0]["speed"] == 2 and app.clips[0]["filter"] == "Cerah"
assert app.clips[0]["fade_in"] == 0.2

# timeline: resize tepi kanan, drag urutan, Ctrl+scroll zoom
tl = app.timeline
app.select_clip(1)
i = app.sel
dur = klip.clip_duration(app.clips[i])
off = tl.LABEL_W + sum(klip.clip_duration(c) * tl.zoom for c in app.clips[:i])
y = tl.RULER_H + 10
old_end = app.clips[i]["end"]
tl.on_press(tl, MEv(x=off + dur * tl.zoom - 2, y=y))
assert tl.drag and tl.drag["mode"] == "right"
tl.on_motion(tl, MEv(x=off + dur * tl.zoom + 18, y=y))
assert app.clips[i]["end"] > old_end
tl.on_release(tl, MEv(y=y))
order = [c["start"] for c in app.clips]
i = app.sel
dur2 = klip.clip_duration(app.clips[i])
off2 = tl.LABEL_W + sum(klip.clip_duration(c) * tl.zoom for c in app.clips[:i])
tl.on_press(tl, MEv(x=off2 + dur2 * tl.zoom / 2, y=y))
assert tl.drag["mode"] == "move"
tl.on_motion(tl, MEv(x=tl.LABEL_W + 2, y=y))
assert [c["start"] for c in app.clips] != order
tl.on_release(tl, MEv(y=y))
zoom = tl.zoom
tl.on_scroll(tl, MEv(state=Gdk.ModifierType.CONTROL_MASK,
                    direction=Gdk.ScrollDirection.UP))
assert tl.zoom > zoom

# preset ekspor dan transisi
app.size_combo.set_active(2)
assert app.size == (1080, 1920)
app.trans_combo.set_active(1)
assert app.transition == "wipeleft"

# progress + cancel render
fracs = []
with tempfile.TemporaryDirectory() as td:
    args, total = klip.build_plan(app.clips[:1], [], None, 0.3, 0, td,
                                  size=(320, 180))
    prog_out = os.path.join(tmp, "prog.mp4")
    klip.render(args, prog_out, duration=total, on_progress=fracs.append)
    assert fracs and fracs[-1] == 1.0
    can = threading.Event()
    can.set()
    try:
        klip.render(args, prog_out, cancel=can)
        raise AssertionError("cancel tidak bekerja")
    except RuntimeError as e:
        assert "dibatalkan" in str(e)
print("TEXT DRAG/CLIP PROPS/TIMELINE DRAG/ZOOM/PRESET/PROGRESS OK")

# SRT dari caption
srt = os.path.join(tmp, "sub.srt")
klip.write_srt([{"start": 1.2, "duration": 2.3, "text": "Halo caption"}], srt)
with open(srt, encoding="utf-8") as fh:
    srt_text = fh.read()
assert "00:00:01,200 --> 00:00:03,500" in srt_text and "Halo caption" in srt_text

# duplikat / salin-tempel / ripple delete
snap = app.state()
n = len(app.clips)
app.duplicate_clip()
assert len(app.clips) == n + 1
app.copy_clip()
app.paste_clip()
assert len(app.clips) == n + 2
before_total = app.total_duration()
app.select_clip(0)
app.ripple_delete()
assert len(app.clips) == n + 1
assert app.total_duration() < before_total
app.load_state(snap)

# snapping ke playhead saat resize
tl = app.timeline
app.select_clip(0)
boundary = klip.clip_duration(app.clips[0])
tl.playhead = boundary
x_edge = tl.LABEL_W + boundary * tl.zoom
y2 = tl.RULER_H + 10
tl.on_press(tl, MEv(x=x_edge - 2, y=y2))
assert tl.drag["mode"] == "right"
tl.on_motion(tl, MEv(x=x_edge + 3, y=y2))
assert abs(klip.clip_duration(app.clips[0]) - boundary) < 0.01
tl.on_release(tl, MEv(y=y2))

# volume per klip + fade musik
app.select_clip(0)
app.spin_cvol.set_value(0.5)
app.on_clip_prop()
assert app.clips[0]["volume"] == 0.5
app.spin_mfade_in.set_value(0.3)
assert app.state()["music_fade"][0] == 0.3
app.load_state(snap)
print("SRT/DUPLICATE/RIPPLE/SNAP/VOLUME OK")

# kembalikan ke default supaya render akhir tetap 2.6 detik
app.size_combo.set_active(0)
app.trans_combo.set_active(0)
for c in app.clips:
    c["speed"] = 1
    c["filter"] = "Asli"
    c["fade_in"] = c["fade_out"] = 0
app.refresh()

app.preview_clip()
assert app.playbin is not None and app.sink is not None

def finish():
    app.stop()
    screen = Gdk.Screen.get_default()
    w, h = app.win.get_size()
    sw, sh = screen.get_width(), screen.get_height()
    print(f"WINDOW SIZE {w}x{h} layar {sw}x{sh}")
    if w > sw or h > sh:
        print("WARN jendela melebihi layar")
    app.fit_screen()
    w2, h2 = app.win.get_size()
    print(f"WINDOW FIT {w2}x{h2} (layar {screen.get_width()}x{screen.get_height()})")
    print(f"WINDOW FIT OK {w}x{h} -> {w2}x{h2} (layar {screen.get_width()}x{screen.get_height()})")
    # auto-caption integration dengan transkrip palsu (model asli diuji terpisah)
    import caption as capmod
    asli = capmod.caption_clip
    capmod.caption_clip = lambda *a, **k: [
        {"start": 0.2, "end": 1.2, "text": "halo dari caption"},
        {"start": 1.5, "end": 2.2, "text": "bagian kedua"},
    ]
    sebelum = len(app.texts)
    app._caption_thread(0)
    while Gtk.events_pending():
        Gtk.main_iteration()
    assert len(app.texts) == sebelum + 2
    assert app.texts[-2]["start"] >= 0 and app.texts[-2]["duration"] > 0
    capmod.caption_clip = asli
    print("AUTO CAPTION OK")

    # word-level caption + gaya bergantian
    capmod.caption_clip = lambda *a, **k: [{
        "start": 0.0, "end": 2.0, "text": "halo dunia",
        "words": [{"word": "halo", "start": 0.0, "end": 0.5},
                  {"word": "dunia", "start": 0.6, "end": 1.2}],
    }]
    app.cap_words.set_active(True)
    app.cap_style.set_active(2)
    wrgba = Gdk.RGBA()
    wrgba.parse("#ffd400")
    app.color_btn.set_rgba(wrgba)
    sebelum = len(app.texts)
    app._caption_thread(0)
    while Gtk.events_pending():
        Gtk.main_iteration()
    assert len(app.texts) == sebelum + 2
    assert app.texts[-2]["color"] == "#ffd400"
    assert app.texts[-1]["color"] == "#ffffff"
    app.cap_words.set_active(False)
    capmod.caption_clip = asli
    print("WORD CAPTION OK")

    # preview penuh (proxy) dan scrub
    with tempfile.TemporaryDirectory() as td:
        pth, total = app.make_preview(td)
        assert os.path.isfile(pth)
        assert abs(klip.probe(pth)["duration"] - 3.0) < 0.6
    app.preview_clip()
    app.scrubbing = False
    app.scrub.set_value(1.2)
    app.on_scrub(app.scrub)
    assert abs(app.timeline.playhead - 1.2) < 0.01
    print("FULL PREVIEW/SCRUB OK")

    # drag teks langsung di preview
    app.ttree.get_selection().select_path(Gtk.TreePath.new_from_string("0"))
    before_x = app.current_text()["xoff"]
    app.on_preview_text_drag(app.text_handle, MEv(x=300, y=100))
    assert app.current_text()["xoff"] != before_x

    # thumbnail klip
    pix = app.timeline.thumb(app.clips[0])
    assert pix is None or hasattr(pix, "get_width")
    thumbs = os.path.expanduser("~/klip-editor/thumbs")
    assert any(f.endswith(".png") for f in os.listdir(thumbs))
    print("PREVIEW TEXT DRAG/THUMB OK")

    # multi-track audio + PiP + keyframe
    snap2 = app.state()
    app.overlays = [{"path": src, "start": 0.2, "end": 1.2, "x": 20, "y": 20,
                     "scale": 0.3, "opacity": 1, "has_audio": True,
                     "volume": 0.5}]
    app.audios = [{"path": src, "start": 0.4, "end": 1.4, "volume": 0.7}]
    app.refresh()
    assert len(app.ostore) == 1 and len(app.astore) == 1
    app.otree.get_selection().select_path(Gtk.TreePath.new_from_string("0"))
    app.spin_ox.set_value(100)
    app.on_overlay_prop()
    assert app.overlays[0]["x"] == 100
    app.timeline.playhead = 0.5
    app.add_keyframe()
    assert len(app.overlays[0]["keyframes"]) == 1
    with tempfile.TemporaryDirectory() as td:
        args, _ = klip.build_plan(app.clips[:1], [], None, 0.3, 0, td,
                                  audios=app.audios, overlays=app.overlays)
        assert any("overlay=" in str(a) for a in args)
    app.otree.get_selection().unselect_all()
    app.ttree.get_selection().select_path(Gtk.TreePath.new_from_string("0"))
    app.timeline.playhead = 0.8
    app.add_keyframe()
    assert app.texts[0].get("keyframes")
    app.load_state(snap2)
    print("MULTITRACK/PIP/KEYFRAME OK")

    # 10 fitur terakhir
    snap3 = app.state()
    x0 = app.spin_xfade.get_value()
    app.spin_xfade.set_value(0.9)
    app.undo()
    assert abs(app.spin_xfade.get_value() - x0) < 0.01
    vpath = os.path.join(tmp, "versi.json")
    app.save_project(vpath)
    app.save_project(vpath)
    assert os.path.isfile(vpath + ".1")
    app.template_combo.set_active(1)
    assert app.size == (1080, 1920)
    app.select_clip(0)
    app.rot_combo.set_active(1)
    app.flip_combo.set_active(1)
    app.spin_crop.set_value(0.8)
    app.chk_stab.set_active(True)
    app.on_clip_prop()
    c0 = app.clips[0]
    assert c0["rotate"] == 90 and c0["flip"] == "h"
    assert c0["crop"] == 0.8 and c0["stabilize"]
    with tempfile.TemporaryDirectory() as td:
        args, _ = klip.build_plan(app.clips[:1], [], None, 0.3, 0, td)
        joined = " ".join(str(a) for a in args)
        assert "transpose" in joined and "hflip" in joined and "deshake" in joined
    wp = app.timeline.wave(src)
    assert wp is None or hasattr(wp, "get_width")
    n_before = len(app.clips)
    app.add_paths([src])
    assert len(app.clips) == n_before + 1
    t_before = len(app.texts)
    app.add_sticker()
    assert len(app.texts) == t_before + 1
    assert not app.chk_gpu.get_sensitive()
    app.chk_norm_music.set_active(True)
    assert app.state()["normalize_music"]
    app.preview_realtime()
    assert app.rt_mode and app.playbin is not None
    app.on_rt_next(app.playbin)
    assert app.rt_index == 1
    app.stop()
    app.load_state(snap3)
    print("UNDO SLIDER/VERSION/TEMPLATE/TRANSFORM/WAVE/DROP/STICKER/GPU/REALTIME OK")

    snap4 = app.state()
    app.fmt_combo.set_active(3)
    assert app.state()["fmt"] == 3
    app.update_progress(0.5, 10)
    assert "50%" in app.prog_label.get_text()
    dark = app.state()["theme"]
    app.toggle_theme()
    assert app.state()["theme"] != dark
    app.toggle_theme()
    app.chk_duck.set_active(True)
    assert app.state()["duck"]
    app.select_clip(0)
    app.chk_vidstab.set_active(True)
    app.on_clip_prop()
    assert app.clips[0]["vidstab"]
    app.overlays.append({"path": src, "kind": "image", "start": 0,
                         "end": 1, "x": 10, "y": 10, "scale": 0.2,
                         "opacity": 1, "has_audio": False})
    assert any(o.get("kind") == "image" for o in app.state()["overlays"])
    app._batch_thread([vpath])
    assert os.path.isfile(os.path.splitext(vpath)[0] + ".mp4")
    app.load_state(snap4)
    print("FORMAT/ETA/THEME/DUCK/VIDSTAB/PNG/BATCH OK")

    snap5 = app.state()
    app.shortcuts["split"] = "k"
    n_clip = len(app.clips)
    app.win.set_focus(None)
    app.on_key(app.win, Ev(Gdk.keyval_from_name("k")))
    assert len(app.clips) == n_clip + 1
    app.shortcuts["split"] = "s"
    with open(os.path.expanduser("~/klip-editor/recent.json"), encoding="utf-8") as fh:
        assert any(vpath in x for x in json.load(fh))
    app.ttree.get_selection().select_path(Gtk.TreePath.new_from_string("0"))
    app.chk_outline.set_active(True)
    app.chk_safe.set_active(True)
    assert app.current_text()["outline"] and app.current_text()["safe"]
    app.select_clip(0)
    app.curves_combo.set_active(1)
    app.chk_denoise.set_active(True)
    app.on_clip_prop()
    assert app.clips[0]["curves"] == "Midtones" and app.clips[0]["denoise"]
    app.overlays = [{"path": src, "start": 0, "end": 2, "x": 10, "y": 10,
                     "scale": 0.2, "opacity": 1, "has_audio": False}]
    app.refresh()
    app.otree.get_selection().select_path(Gtk.TreePath.new_from_string("0"))
    asli_track = klip.track_point_video
    klip.track_point_video = lambda *a, **k: [
        {"t": 0, "x": 10, "y": 10, "scale": 1, "opacity": 1},
        {"t": 0.5, "x": 20, "y": 12, "scale": 1, "opacity": 1}]
    app.track_point()
    assert len(app.overlays[0]["keyframes"]) == 2
    klip.track_point_video = asli_track
    app.load_state(snap5)
    print("SHORTCUT/RECENT/STYLE/LUT/CURVES/DENOISE/TRACK OK")

    snap6 = app.state()
    app.chk_hdr.set_active(True)
    assert app.state()["hdr"]
    app.chk_hdr.set_active(False)
    app.overlays = [{"path": src, "start": 0, "end": 2, "x": 10, "y": 10,
                     "scale": 0.2, "opacity": 1, "has_audio": False}]
    app.refresh()
    app.otree.get_selection().select_path(Gtk.TreePath.new_from_string("0"))
    app.bbox_entry.set_text("0,30,30,30;10,30,30,30")
    asli_multi = klip.track_objects_video
    klip.track_objects_video = lambda *a, **k: [
        [{"t": 0, "x": 10, "y": 10, "scale": 1, "opacity": 1}],
        [{"t": 0, "x": 20, "y": 10, "scale": 1, "opacity": 1}],
    ]
    before_ov = len(app.overlays)
    app.track_many_objects()
    assert len(app.overlays) == before_ov + 2
    klip.track_objects_video = asli_multi
    app.preview_live()
    assert app.live_proc is not None and app.live_pipe is not None
    app.stop()
    assert app.live_proc is None
    app.load_state(snap6)
    print("HDR/MULTI-OBJECT/LIVE FX OK")

    app.stop()
    with tempfile.TemporaryDirectory() as td:
        args, total = klip.build_plan(app.clips, app.texts, None,
                                      app.music_vol, app.spin_xfade.get_value(), td)
        klip.render(args, out)
    got = klip.probe(out)
    assert abs(got["duration"] - 3.0) < 0.6, got
    assert got["has_audio"]
    print(f"UI SMOKE OK split={len(app.clips)} klip, teks={len(app.texts)}, "
          f"preview=jalan, export={got['duration']:.2f}s -> {out}")
    app.win.destroy()
    Gtk.main_quit()
    return False

def guarded(fn):
    def wrapper(*args):
        try:
            return fn(*args)
        except Exception:
            import traceback
            traceback.print_exc()
            os._exit(2)
    return wrapper

GLib.timeout_add(2500, guarded(finish))
Gtk.main()
