"""[Nau] 28/11/2026: detector de palmadas para el oyente (sin Whisper, casi sin CPU).

Una palmada es un golpe fuerte, muy corto y con muchos agudos. Medido con los Yealink UH34:
palmada pico 0,64–0,83, ~10 ms, 39–77 % de energía por encima de 2 kHz; la voz, 0,28–0,39,
55–180 ms, 1–2 %; un golpe en la mesa, 0,47, 25 ms, 17 %. Las palmadas separadas entre
MIN_GAP_S y MAX_GAP_S forman una tanda; tras MAX_GAP_S sin otra, push() devuelve cuántas hubo.
Si en medio suena otra cosa fuerte (voz, un golpe) o el ritmo es muy irregular, no cuenta.
"""

from __future__ import annotations

import numpy as np

SAMPLE_RATE = 16000
WIN = 80  # ventanas de 5 ms
WIN_S = WIN / SAMPLE_RATE
HISTORY = 6  # 30 ms antes del golpe, que deben ir mucho más bajos
LOOKAHEAD = 12  # 60 ms después, para medir cuánto dura
SKIP = 16  # tras un golpe, 80 ms sin buscar otro (su cola y el rebote de la habitación)

ONSET_MIN = 0.05  # un golpe empieza por encima de esto…
ONSET_JUMP = 4.0  # …y al menos 4 veces más fuerte que los 30 ms anteriores
DECAY = 0.25  # dura hasta caer a un 25 % de su pico
CLAP_MIN_PEAK = 0.30
CLAP_MAX_MS = 30
CLAP_MIN_TREBLE = 0.30  # parte de la energía por encima de TREBLE_HZ
TREBLE_HZ = 2000
TREBLE_SAMPLES = 480  # 30 ms desde el golpe
NOISE_LEVEL = 0.10  # cualquier otra cosa así de fuerte durante la tanda la anula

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
            too_long = tail + 1 >= end or (tail - w + 1) * WIN_S * 1000 > CLAP_MAX_MS
            if not too_long and peak >= CLAP_MIN_PEAK and self._treble(w) >= CLAP_MIN_TREBLE:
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
        if dirty or (gaps.size and gaps.max() / gaps.min() > MAX_IRREGULARITY):
            return None
        return len(claps)
