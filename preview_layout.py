"""Buka Klip dengan data contoh untuk cek tampilan."""
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, "/home/dana/klip-editor")
import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gst", "1.0")
from gi.repository import Gst, Gtk
import klip

tmp = tempfile.mkdtemp(prefix="klip-demo-")
klip.PROJECT_FILE = os.path.join(tmp, "project.json")
paths = []
for i, src in enumerate(("testsrc", "testsrc2")):
    p = os.path.join(tmp, f"klip{i}.mp4")
    subprocess.run([klip.FF, "-y", "-v", "error", "-f", "lavfi",
                    "-i", f"{src}=size=640x360:rate=15:d=6", "-f", "lavfi",
                    "-i", "sine=frequency=440:duration=6", "-c:v", "libx264",
                    "-c:a", "aac", "-shortest", p], check=True)
    paths.append(p)
Gst.init(None)
app = klip.App()
for p in paths:
    info = klip.probe(p)
    app.clips.append({"path": p, "start": 0.0, "end": info["duration"],
                      "has_audio": info["has_audio"]})
app.texts = [{"text": "Judul video", "start": 0.5, "duration": 3, "pos": "Bawah"},
             {"text": "Bagian dua", "start": 7, "duration": 3, "pos": "Tengah"}]
app.overlays = [{"path": paths[0], "start": 0.5, "end": 4.0, "x": 20, "y": 20,
                 "scale": 0.3, "opacity": 0.8, "has_audio": True,
                 "volume": 0.5,
                 "keyframes": [{"t": 0.5, "x": 20, "y": 20, "scale": 0.2,
                                "opacity": 0.4},
                               {"t": 3.5, "x": 300, "y": 100, "scale": 0.4,
                                "opacity": 1.0}]}]
app.audios = [{"path": paths[1], "start": 1.0, "end": 5.0, "volume": 0.6}]
app.refresh()
app.left.set_current_page(4)
Gtk.main()
