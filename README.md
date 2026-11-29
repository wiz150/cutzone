# CutZone - editor video lokal Ubuntu

Aplikasi desktop GTK3 (bukan web). Butuh Python sistem `/usr/bin/python3` (sudah punya PyGObject + GStreamer) dan ffmpeg.

## Jalankan

- Jendela otomatis mengikuti ukuran layar (maks 1360x820) dan bisa di-resize; Menu → **Pas ke layar** untuk mengembalikan ukuran pas
- Klik **CutZone Editor** di menu aplikasi, atau
- `~/cutzone/.venv/bin/python ~/cutzone/cutzone.py`

Auto-caption butuh venv ini (faster-whisper). Model `tiny` sudah terunduh di `~/klip-editor/models`; `base`/`small` diunduh saat dipilih.

## Fitur

- Tata letak ala editor desktop: header gelap + tombol ekspor, rail kiri (Media/Audio/Teks/Transisi), preview tengah, panel PROPERTIES kanan, timeline bawah dengan trek V1/A1/T1, ruler dan playhead (klik ruler untuk pindah posisi, klik blip untuk pilih klip)
- Tambah beberapa video (mp4/mkv/mov/webm/avi/m4v), urut naik/turun
- Potong tiap klip lewat kolom In/Out (detik), tombol Split di posisi tertentu
- Transisi fade antarklip (detik)
- Simpan/Buka proyek `.json` lewat header, autosave otomatis ke `~/klip-editor/project.json` dan dimuat ulang saat aplikasi dibuka
- Undo/redo: Ctrl+Z / Ctrl+Shift+Z (atau Ctrl+Y)
- Shortcut keyboard bisa diubah lewat Menu → Ubah shortcut (default: Space play, S split, Delete hapus, Ctrl+C/V/D salin/tempel/duplikat); daftar proyek terakhir di Menu → Proyek terakhir
- Teks overlay: isi, waktu mulai, durasi, posisi, font/ukuran/warna, animasi Fade/Geser, titik posisi bisa digeser di mini-preview
- Musik latar opsional + volume
- Per klip: kecepatan 0.25-4x, filter warna, import LUT .cube, kurva warna Midtones/Shadows/Highlights, fade audio, volume, rotasi/flip/crop, stabilisasi, denoise audio; normalisasi audio/musik dan audio ducking
- Duplikat, salin-tempel, hapus rapih, snapping, drag-drop file dari file manager; template Standar/9:16/Kotak; versi proyek .1/.2/.3 dan tombol Pulihkan; undo untuk slider; daftar shortcut tombol ?; waveform trek audio
- Auto-caption dari audio klip (Whisper lokal, pilihan model tiny/base/small, bahasa Auto/id/en) dengan offset timeline otomatis + ekspor SRT; mode kata-per-kata dengan warna per kata dari color button; outline teks dan posisi aman; stiker glyph + PNG (opsional hapus latar AI via rembg)
- Transisi: fade, wipe kiri/kanan, geser kiri/kanan
- Multi-track audio: trek audio tambahan (A2) dengan volume sendiri, dicampur ke export
- PiP overlay video (V2): ukuran, posisi, opak, dan audio opsional
- Keyframe posisi/skala/opak untuk PiP dan teks dengan easing Linear/Smooth/Elastic; preset animasi Pop/Bounce; keyframe warna (brightness/contrast/saturation) per klip
- Timeline 5 trek: V1, V2, A1, A2, T1; drag klip, trim, thumbnail, waveform, rail ikon, Ctrl+scroll zoom, snapping, drag-drop file; motion tracking satu objek dan banyak objek (TrackerMIL) ke keyframe; hapus latar video PiP via rembg; scopes warna (waveform/vectorscope) lewat Menu; template proyek bisa disimpan/dibagikan; proxy preview 640x360; panel riwayat undo; toggle tema; asosiasi file .klip.json
- Preview klip, preview realtime potongan, **Live FX** (efek dirender langsung ke preview lewat GStreamer appsrc), atau preview penuh hasil edit (proxy 640x360), dengan slider scrub dan pegangan teks yang bisa digeser langsung di preview
- Ekspor MP4 / WebM / GIF / MP3, preset 1280x720 / 1920x1080 / 1080x1920 / 1080x1080, CRF/bitrate manual, HDR tone-map ke H.264 10-bit, progress bar dengan ETA dan tombol Batal, batch export dan antrean render

Installer Windows: https://github.com/wiz150/cutzone/actions/runs/46227107963/artifacts/15297145048 (artefak `CutZone-Setup.zip`, berisi `CutZone-Setup.exe`, ~333 MB). Artefak GitHub biasanya kedaluwarsa setelah ~90 hari.

## Windows

Verifikasi hosted CI: https://github.com/wiz150/cutzone/actions/runs/46225988591 — **success** (`windows-latest`, MSYS2 UCRT64). Engine selftest dan GUI smoke keduanya hijau di Windows asli. Cara pasang manual: MSYS2 UCRT64 + paket `gtk3`, `python`, `python-gobject`, `python-cairo`, `gstreamer`, `gst-plugins-base/good/bad`, `gst-plugin-gtk`, `ffmpeg`, `adwaita-icon-theme`; lalu `python klip.py`. Data disimpan di `%APPDATA%\CutZone`. Fitur AI (Whisper/rembg/OpenCV) dilewati di CI karena wheel Python 3.14 tidak tersedia — di Windows dengan Python 3.11/3.12 bisa dipasang manual.

## Uji

- `~/cutzone/.venv/bin/python ~/cutzone/cutzone.py --selftest` - render uji tanpa GUI
- `DISPLAY=:0 ~/cutzone/.venv/bin/python ~/cutzone/gui_smoke.py` - uji GUI: split, teks, preview, export

## Batas

Ini editor lokal, bukan klon penuh CapCut: background removal AI (rembg/u2net) untuk video PiP frame-per-frame dan lambat; motion tracking memakai TrackerMIL (satu atau banyak bbox, tapi bukan re-identifikasi objek yang hilang); de-reverb masih aproksimasi (afftdn/highpass/lowpass/compand), bukan inverse convolution; Live FX memakai GStreamer appsrc dengan renderer ffmpeg 320x180, jadi bukan pipeline efek native GStreamer; HDR tone-map memakai `tonemap=hable` + H.264 10-bit, bukan mastering HDR penuh dengan metadata. GPU/VAAPI sudah ditulis di engine dan libva 2.22 sudah saya build user-local di `~/cutzone/va-local`, tetapi VAAPI masih gagal inisialisasi (`Failed to initialise VAAPI connection`) karena driver/device tidak bisa dipakai — tombol tetap dinonaktifkan. Export memakai CPU, jadi video panjang bisa lambat. Path ffmpeg ditulis absolut di `cutzone.py` (`FF`/`FP`); kalau dipindah, ubah dua baris itu.
