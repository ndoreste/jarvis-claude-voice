"""Compara modelos de Whisper con tu voz: cuántas palabras falla cada uno y cuánto tarda.

Uso (desde tu carpeta jarvis, con la API de Jarvis en marcha):
    src\.venv\Scripts\python.exe <repo>\scripts\medir-acento.py <carpeta con los .wav> <referencias.txt>

referencias.txt: el texto de cada audio, uno por línea y en el mismo orden que los .wav
(por nombre); «-» para un audio que no quieras contar. Ver docs/acento.md.
Escribe resultados.json en la carpeta de los audios. No guarda nada fuera de ella.
"""
from __future__ import annotations

import json
import re
import sys
import time
import unicodedata
import urllib.request
import uuid
from pathlib import Path

JARVIS = Path.cwd()  # tu carpeta jarvis (la que tiene src\ y data\)
sys.path.insert(0, str(JARVIS / "src" / "src"))
sys.path.insert(0, str(JARVIS / "bin"))
sys.stdout.reconfigure(encoding="utf-8")

NUMBERS = {"cero": "0", "uno": "1", "una": "1", "un": "1", "dos": "2", "tres": "3", "cuatro": "4",
           "cinco": "5", "seis": "6", "siete": "7", "ocho": "8", "nueve": "9", "diez": "10",
           "once": "11", "doce": "12", "cincuenta": "50"}


def words(text: str) -> list[str]:
    text = unicodedata.normalize("NFD", text.casefold())
    text = "".join(c for c in text if unicodedata.category(c) != "Mn")
    return [NUMBERS.get(w, w) for w in re.findall(r"[a-z0-9]+", text)]


def sound(w: str) -> str:
    """Seseo y compañía, como sound_key de escucha.py."""
    w = re.sub(r"c(?=[ei])", "s", w).replace("z", "s").replace("ll", "y").replace("v", "b")
    w = re.sub(r"(?<!c)h", "", w)
    return w[:-1] if len(w) > 3 and w.endswith("s") else w


def errors(ref: str, hyp: str, by_sound: bool = False) -> tuple[int, int]:
    r, h = words(ref), words(hyp)
    if by_sound:
        r, h = [sound(w) for w in r], [sound(w) for w in h]
    # distancia de edición por palabras
    prev = list(range(len(h) + 1))
    for i, rw in enumerate(r, 1):
        cur = [i] + [0] * len(h)
        for j, hw in enumerate(h, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (rw != hw))
        prev = cur
    return prev[-1], len(r)


def api_transcribe(wav: bytes, model: str = "") -> str:
    boundary = uuid.uuid4().hex
    fields = {"language": "es", **({"model": model} if model else {})}
    parts = []
    for name, value in fields.items():
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode())
    parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.wav\"\r\n"
                 "Content-Type: audio/wav\r\n\r\n".encode() + wav + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    req = urllib.request.Request("http://127.0.0.1:8000/v1/speech/transcribe", data=b"".join(parts),
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return str(json.loads(resp.read()).get("text", "")).strip()


def main() -> None:
    folder = Path(sys.argv[1])
    refs = [None if line.strip() == "-" else line.strip()
            for line in Path(sys.argv[2]).read_text(encoding="utf-8").splitlines() if line.strip()]
    wavs = sorted(folder.glob("*.wav"))
    assert len(wavs) == len(refs), f"{len(wavs)} audios y {len(refs)} referencias"
    audio = [p.read_bytes() for p in wavs]

    from openjarvis.speech import faster_whisper as fw
    from openjarvis.speech.openvino_whisper import OpenVinoWhisper, _wav_to_float

    prompt = fw.INITIAL_PROMPT

    def fw_model(size: str):
        from faster_whisper import WhisperModel

        model = WhisperModel(size, device="cpu", compute_type="int8", cpu_threads=8)

        def run(wav: bytes) -> str:
            segs, _ = model.transcribe(_wav_to_float(wav), language="es", beam_size=1, vad_filter=True,
                                       initial_prompt=prompt, hotwords=fw.HOTWORDS,
                                       condition_on_previous_text=False, without_timestamps=True)
            return " ".join(s.text.strip() for s in segs).strip()
        return run

    def ov_gpu(wav: bytes, _cache={}) -> str:
        if "m" not in _cache:
            import openjarvis.speech.openvino_whisper as ovw

            ovw.DEVICES = ("GPU",)
            _cache["m"] = OpenVinoWhisper("whisper-small-int8-ov")
        return _cache["m"].transcribe(wav, "es", prompt, fw.HOTWORDS) or ""

    systems = {
        "base_actual (despertar)": lambda w: api_transcribe(w),
        "small_npu_actual (conversación)": lambda w: api_transcribe(w, "small"),
        "small_gpu_con_vocabulario": ov_gpu,
        "small_cpu_con_vocabulario": fw_model("small"),
        "medium_cpu_con_vocabulario": fw_model("medium"),
    }
    results: dict = {}
    for name, run in systems.items():
        run(audio[0])  # calienta (carga o compila el modelo)
        rows, errs, errs_sound, total, seconds = [], 0, 0, 0, 0.0
        for wav, ref in zip(audio, refs):
            t = time.perf_counter()
            hyp = run(wav)
            dt = time.perf_counter() - t
            if ref is None:
                continue
            e, n = errors(ref, hyp)
            es, _ = errors(ref, hyp, by_sound=True)
            errs, errs_sound, total, seconds = errs + e, errs_sound + es, total + n, seconds + dt
            rows.append({"ref": ref, "hyp": hyp, "errores": e, "errores_sin_seseo": es, "s": round(dt, 2)})
        results[name] = {"WER": round(100 * errs / total, 1), "WER_sin_seseo": round(100 * errs_sound / total, 1),
                         "s_por_frase": round(seconds / len(rows), 2), "frases": rows}
        print(f"{name}: WER {results[name]['WER']} %  (sin contar seseo {results[name]['WER_sin_seseo']} %), "
              f"{results[name]['s_por_frase']} s por frase", flush=True)
    (folder / "resultados.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
