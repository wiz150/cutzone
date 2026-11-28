"""Auto-caption lokal: ekstrak audio lalu transkrip pakai faster-whisper."""
import os
import subprocess
import tempfile

DOWNLOAD_ROOT = os.path.expanduser("~/klip-editor/models")
_MODELS = {}


def extract_audio(ffmpeg, video, wav):
    subprocess.run(
        [ffmpeg, "-y", "-v", "error", "-i", video, "-vn", "-ac", "1",
         "-ar", "16000", "-c:a", "pcm_s16le", wav], check=True)


def get_model(name):
    if name not in _MODELS:
        from faster_whisper import WhisperModel
        _MODELS[name] = WhisperModel(name, device="cpu", compute_type="int8",
                                     download_root=DOWNLOAD_ROOT)
    return _MODELS[name]


def transcribe(wav, model_name="tiny", language=None, word_timestamps=False):
    segments, _ = get_model(model_name).transcribe(
        wav, language=language, beam_size=1, vad_filter=True,
        word_timestamps=word_timestamps)
    out = []
    for s in segments:
        text = s.text.strip()
        if not text:
            continue
        item = {"start": s.start, "end": s.end, "text": text}
        if word_timestamps and s.words:
            item["words"] = [{"word": w.word.strip(), "start": w.start,
                              "end": w.end} for w in s.words if w.word.strip()]
        out.append(item)
    return out


def caption_clip(ffmpeg, video, model_name="tiny", language=None,
                 word_timestamps=False):
    with tempfile.TemporaryDirectory(prefix="klip-cap-") as td:
        wav = os.path.join(td, "audio.wav")
        extract_audio(ffmpeg, video, wav)
        return transcribe(wav, model_name, language, word_timestamps)
