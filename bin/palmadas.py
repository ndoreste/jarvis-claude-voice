"""[Nau] 28/11/2026: detector de palmadas para el oyente (sin Whisper, casi sin CPU).

Una palmada es un golpe fuerte y muy corto (ver los límites, medidos con los Yealink UH34). Las palmadas separadas entre
MIN_GAP_S y MAX_GAP_S forman una tanda; tras MAX_GAP_S sin otra, push() devuelve cuántas hubo.
Si en medio suena otra cosa fuerte (voz, un golpe) o el ritmo es muy irregular, no cuenta.
"""

from __future__ import annotations

import logging
import queue
import threading
import time

import numpy as np

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000
WIN = 80  # ventanas de 5 ms
WIN_S = WIN / SAMPLE_RATE
HISTORY = 6  # 30 ms antes del golpe, que deben ir mucho más bajos
LOOKAHEAD = 12  # 60 ms después, para medir cuánto dura
SKIP = 16  # tras un golpe, 80 ms sin buscar otro (su cola y el rebote de la habitación)

ONSET_MIN = 0.05  # un golpe empieza por encima de esto…
ONSET_JUMP = 4.0  # …y al menos 4 veces más fuerte que los 30 ms anteriores
DECAY = 0.25  # dura hasta caer a un 25 % de su pico
# 28/11/2026 (2.ª medición, 18 palmadas con y sin auriculares puestos): pico 0,45–0,85,
# 5–20 ms, pero agudos de 12 a 83 % según cómo se dé la palmada. Con 30 % de agudos se
# perdían 9 de 18 (la interfaz no se cerraba). Lo que las separa de la voz (55–180 ms) y del
# golpe en la mesa (25 ms) es sobre todo lo poco que duran.
CLAP_MIN_PEAK = 0.20
CLAP_MAX_MS = 20
# 3.ª medición (micro del portátil sin filtro): 7 de 7 palmadas, 0,34–0,82, 5–20 ms, agudos 5–68 %.
# Prueba de Nau (19:18): una palmada de 0,79 y 15 ms con un 3 % de agudos se perdió. La voz y
# los golpes en la mesa ya caen por durar más (50–60+ ms en la misma prueba).
CLAP_MIN_TREBLE = 0.01  # parte de la energía por encima de TREBLE_HZ
TREBLE_HZ = 2000
TREBLE_SAMPLES = 480  # 30 ms desde el golpe
NOISE_LEVEL = 0.10  # cualquier otra cosa así de fuerte durante la tanda la anula
NOTE_MIN_PEAK = 0.15  # golpes bruscos desde aquí se apuntan en el log con sus medidas
NOTES_MAX = 20  # como mucho, por tramo de audio

MIN_GAP_S = 0.12  # más juntos es el mismo golpe
MAX_GAP_S = 0.70  # más separados ya no es la misma tanda (y es lo que espera a una tercera)
QUIET_BEFORE_S = 0.30  # la tanda no puede empezar pegada a otro ruido fuerte
MAX_IRREGULARITY = 2.0  # hueco más largo / más corto


class ClapDetector:
    """Recibe el micro en tramos (int16, 16 kHz) y avisa al acabar una tanda de palmadas."""

    def __init__(self) -> None:
        self._audio = np.zeros(0)
        self._base = 0  # ventana (absoluta) a la que corresponde _audio[0]
        self._next = HISTORY  # siguiente ventana (absoluta) por examinar
        self._claps: list[float] = []
        self._dirty = False
        self._last_noise = float("-inf")
        self._notes: list[str] = []

    def push(self, frame: np.ndarray) -> int | None:
        """Devuelve el número de palmadas al acabar una tanda válida, o None."""
        self._audio = np.concatenate([self._audio, frame.astype(np.float64) / 32768])
        n = len(self._audio) // WIN
        env = np.abs(self._audio[: n * WIN]).reshape(n, WIN).max(axis=1)
        result = None
        while self._next + LOOKAHEAD <= self._base + n:
            w = self._next - self._base
            result = self._finish((self._base + w) * WIN_S) or result
            self._next = self._base + self._examine(env, w)
        result = self._finish(self._next * WIN_S) or result
        drop = min(max(0, self._next - HISTORY - self._base), n)
        if drop:
            self._audio = self._audio[drop * WIN:]
            self._base += drop
        return result

    def _examine(self, env: np.ndarray, w: int) -> int:
        """Mira la ventana w; devuelve la siguiente que hay que mirar."""
        at = (self._base + w) * WIN_S
        level = env[w]
        if level > ONSET_MIN and level > env[w - HISTORY:w].max() * ONSET_JUMP:
            end = w + LOOKAHEAD
            top = w
            while top + 1 < end and env[top + 1] >= env[top]:
                top += 1
            peak = env[top]
            tail = top
            while tail + 1 < end and env[tail + 1] > peak * DECAY:
                tail += 1
            ms = (tail - w + 1) * WIN_S * 1000
            too_long = tail + 1 >= end or ms > CLAP_MAX_MS
            treble = self._treble(w)
            faults = [name for name, bad in (("flojo", peak < CLAP_MIN_PEAK), ("largo", too_long),
                                             ("grave", treble < CLAP_MIN_TREBLE)) if bad]
            if peak >= NOTE_MIN_PEAK:
                self._note(f"golpe {peak:.2f}, {ms:.0f}{'+' if tail + 1 >= end else ''} ms, "
                           f"agudos {treble * 100:.0f} %: {'palmada' if not faults else ', '.join(faults)}")
            if not faults:
                self._on_clap(at)
            elif peak >= NOISE_LEVEL:
                self._on_noise(at)
            return tail + SKIP
        if level >= NOISE_LEVEL:
            self._on_noise(at)
        return w + 1

    def _treble(self, w: int) -> float:
        seg = self._audio[w * WIN: w * WIN + TREBLE_SAMPLES]
        spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)))) ** 2
        freqs = np.fft.rfftfreq(len(seg), 1 / SAMPLE_RATE)
        total = spec.sum()
        return float(spec[freqs > TREBLE_HZ].sum() / total) if total > 0 else 0.0

    def _on_clap(self, at: float) -> None:
        if self._claps and at - self._claps[-1] < MIN_GAP_S:
            return
        if not self._claps:
            self._dirty = at - self._last_noise < QUIET_BEFORE_S
        self._claps.append(at)

    def _on_noise(self, at: float) -> None:
        self._last_noise = at
        if self._claps:
            self._dirty = True

    def _finish(self, now: float) -> int | None:
        if not self._claps or now - self._claps[-1] <= MAX_GAP_S:
            return None
        claps, dirty = self._claps, self._dirty
        self._claps, self._dirty = [], False
        gaps = np.diff(claps)
        if dirty:
            if len(claps) > 1:
                self._note(f"tanda de {len(claps)} anulada: otro ruido fuerte justo antes o en medio")
            return None
        if gaps.size and gaps.max() / gaps.min() > MAX_IRREGULARITY:
            self._note(f"tanda de {len(claps)} anulada: ritmo irregular "
                       f"({', '.join(f'{g:.2f}' for g in gaps)} s)")
            return None
        return len(claps)

    def _note(self, text: str) -> None:
        if len(self._notes) < NOTES_MAX:
            self._notes.append(text)

    def drain_notes(self) -> list[str]:
        """Lo que casi fue palmada y por qué no (solo medidas, nunca audio), para el log."""
        notes, self._notes = self._notes, []
        return notes


# ── Segundo micro solo para palmadas ──────────────────────────────────────────
# [Nau] 28/11/2026: el micro del portátil (Intel Smart Sound) lleva una supresión de ruido de
# Windows que deja pasar la voz y BORRA las palmadas (pico 0,00 en 20 s de palmadas). Su
# entrada WDM-KS («Varios micrófonos 2» en este PC) no pasa por esos efectos: ahí llegaron 7
# de 7. Jarvis sigue entendiendo la voz por el micro predeterminado (con su filtro) y las
# palmadas se escuchan además por esta entrada, aunque haya unos auriculares conectados.
RAW_RETRY_S = 30.0  # si la entrada no está o falla, se vuelve a intentar cada tanto
RAW_BLOCK_S = 0.08
RAW_SILENT_S = 5.0  # sin audio tanto tiempo, se cierra y se vuelve a abrir


class RawMicClaps:
    """Hilo que escucha palmadas por una entrada de audio concreta (por su nombre)."""

    def __init__(self, device_name: str) -> None:
        self._name = device_name.strip()
        self._found: queue.Queue[int] = queue.Queue()
        self._notes: queue.Queue[str] = queue.Queue(maxsize=100)
        self._detector = ClapDetector()
        self._lock = threading.Lock()
        self._started = False
        self.active = False

    def start(self) -> None:
        if self._name and not self._started:
            self._started = True
            threading.Thread(target=self._run, daemon=True, name="palmadas-micro").start()

    def take(self) -> int | None:
        """La última tanda encontrada (o None)."""
        count = None
        while True:
            try:
                count = self._found.get_nowait()
            except queue.Empty:
                return count

    def notes(self) -> list[str]:
        out = []
        while True:
            try:
                out.append(self._notes.get_nowait())
            except queue.Empty:
                return out

    def clear(self) -> None:
        """Olvida lo oído (tras una charla o mientras Escriba dicta)."""
        with self._lock:
            self._detector = ClapDetector()
        self.take()
        self.notes()

    def _device(self) -> tuple[int, int, int] | None:
        import sounddevice as sd

        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] > 0 and d["name"].strip().startswith(self._name):
                rate = int(d["default_samplerate"])
                if rate % SAMPLE_RATE == 0:
                    return i, rate, min(2, int(d["max_input_channels"]))
        return None

    def _run(self) -> None:
        import sounddevice as sd

        warned = False
        while True:
            found = self._device()
            if found is None:
                if not warned:
                    log.info("Palmadas: no encuentro la entrada «%s»; solo por el micro de la voz", self._name)
                    warned = True
                time.sleep(RAW_RETRY_S)
                continue
            index, rate, channels = found
            step = rate // SAMPLE_RATE
            blocks: queue.Queue[np.ndarray] = queue.Queue(maxsize=200)

            def on_audio(indata: np.ndarray, *_args) -> None:  # WDM-KS solo admite callback
                try:
                    blocks.put_nowait(indata[:, 0].copy())
                except queue.Full:
                    pass

            try:
                with sd.InputStream(device=index, samplerate=rate, channels=channels, dtype="int16",
                                    blocksize=int(rate * RAW_BLOCK_S), callback=on_audio):
                    log.info("Palmadas: escucho también por «%s» (sin los efectos de Windows)", self._name)
                    warned, self.active = False, True
                    while True:
                        try:
                            block = blocks.get(timeout=RAW_SILENT_S)
                        except queue.Empty:
                            raise RuntimeError(f"no entrega audio desde hace {RAW_SILENT_S:.0f} s") from None
                        mono = block.astype(np.float64)
                        mono = mono[: len(mono) // step * step].reshape(-1, step).mean(axis=1)
                        self._feed(mono.astype(np.int16))
            except Exception as exc:  # noqa: BLE001 - la entrada desaparece o falla: se reintenta
                self.active = False
                log.info("Palmadas: la entrada «%s» falló (%s); reintento en %.0f s",
                         self._name, exc, RAW_RETRY_S)
                time.sleep(RAW_RETRY_S)

    def _feed(self, frame: np.ndarray) -> None:
        with self._lock:
            count = self._detector.push(frame)
            notes = self._detector.drain_notes()
        for note in notes:
            try:
                self._notes.put_nowait(note)
            except queue.Full:
                break
        if count is not None:
            self._found.put(count)
