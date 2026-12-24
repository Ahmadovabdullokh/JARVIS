import asyncio
import os
import queue
import re
import subprocess
import threading
import time

import imageio_ffmpeg
import sounddevice as sd

from app.logging import get_logger
from app.persona import clean_for_speech

log = get_logger(__name__)

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?…])\s+")

# Резервная цепочка для мужского персонажа (JARVIS). Для женских
# персонажей цепочка берётся из app/characters.py, а здесь остаётся
# только женский запасной вариант.
# ru-RU-DmitryNeural стабильно отдаёт NoAudioReceived, поэтому
# базовые голоса — мужские мультиязычные Edge-голоса.
FALLBACK_VOICES = (
    "en-US-BrianMultilingualNeural",
    "en-US-AndrewMultilingualNeural",
)

FEMALE_FALLBACK_VOICES = (
    "en-US-AvaMultilingualNeural",
    "en-US-EmmaMultilingualNeural",
)

# Голос включается только явно (персонажем или tts_voices), поэтому
# здесь осталось лишь заведомо нерабочее.
BLOCKED_VOICES = {
    "ru-RU-DmitryNeural",       # NoAudioReceived
    "ru-RU-SvetlanaNeural",     # NoAudioReceived
    "ru-RU-DariyaNeural",       # NoAudioReceived
}

VOICE_FAILURE_TTL = 600

OFFLINE_MALE_MARKERS = (
    "male",
    "pavel",
    "dmitry",
    "dmitri",
    "ruslan",
    "yuri",
    "yuriy",
    "maxim",
    "artem",
    "aidar",
)

OFFLINE_FEMALE_MARKERS = (
    "female",
    "irina",
    "svetlana",
    "zira",
    "aria",
    "jenny",
    "sonia",
)


def _hidden_window_kwargs():
    """Kwargs to spawn console subprocesses without a visible console window."""
    if os.name != "nt":
        return {}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = 0  # SW_HIDE
    return {
        "creationflags": subprocess.CREATE_NO_WINDOW,
        "startupinfo": startupinfo,
    }


def split_sentences(text: str, max_chars: int = 400):
    """Делит текст на предложения для потоковой озвучки.

    Длинные предложения без знаков препинания режутся по max_chars,
    чтобы первая фраза начала звучать как можно раньше.
    """

    parts = []
    for chunk in _SENTENCE_SPLIT.split(text):
        chunk = chunk.strip()
        while len(chunk) > max_chars:
            cut = chunk.rfind(" ", 0, max_chars)
            if cut < max_chars // 2:
                cut = max_chars
            parts.append(chunk[:cut].strip())
            chunk = chunk[cut:].strip()
        if chunk:
            parts.append(chunk)
    return parts or [text]


def _normalize_gender(gender) -> str:
    return "female" if str(gender or "").strip().lower() == "female" else "male"


def _voice_text(voice) -> str:
    return (
        f"{getattr(voice, 'id', '')} "
        f"{getattr(voice, 'name', '')} "
        f"{getattr(voice, 'gender', '')}"
    ).lower()


def _is_male_offline_voice(voice) -> bool:
    text = _voice_text(voice)
    if any(marker in text for marker in OFFLINE_FEMALE_MARKERS):
        return False
    if str(getattr(voice, "gender", "") or "").strip().lower() == "male":
        return True
    return any(marker in text for marker in OFFLINE_MALE_MARKERS)


def _is_offline_voice_of_gender(voice, gender: str) -> bool:
    if gender != "female":
        return _is_male_offline_voice(voice)
    text = _voice_text(voice)
    if str(getattr(voice, "gender", "") or "").strip().lower() == "female":
        return True
    return any(marker in text for marker in OFFLINE_FEMALE_MARKERS)


def _is_russian_voice(voice) -> bool:
    text = _voice_text(voice)
    languages = " ".join(
        str(item)
        for item in (getattr(voice, "languages", []) or [])
    ).lower()
    return (
        "russian" in text
        or "ru-ru" in text
        or "ru_ru" in text
        or languages.startswith("ru")
        or "ru_" in languages
        or "ru-ru" in languages
    )


class TTS:
    def __init__(
        self,
        rate: int = 175,
        voice: str = "en-US-BrianMultilingualNeural",
        pitch: str = "-12Hz",
        voices=None,
        offline_fallback: bool = True,
        output_device=None,
        stream_sentences: bool = True,
        gender: str = "male",
        fallback_voices=None,
    ):
        self.voice = voice
        self.pitch = pitch
        self.rate_value = rate
        self.rate = self._convert_rate(rate)
        self.offline_fallback = bool(offline_fallback)
        self.output_device = output_device
        self.stream_sentences = bool(stream_sentences)
        self.gender = _normalize_gender(gender)

        self.sample_rate = 24000
        self.channels = 1

        self.voices = self._build_chain(voice, voices, fallback_voices)

        self.ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()

        self._process = None
        self._process_lock = threading.Lock()
        self._speak_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._voice_failures: dict[str, float] = {}

        device_info = (
            f", устройство: {output_device}" if output_device else ""
        )
        log.info("[TTS] Streaming Edge TTS")
        log.info(f"[TTS] Голоса: {', '.join(self.voices)}")
        log.info(f"[TTS] Скорость: {self.rate}")
        log.info(f"[TTS] Pitch: {self.pitch}{device_info}")
        log.info(f"[TTS] FFmpeg: {self.ffmpeg}")

    def _build_chain(self, voice, voices=None, fallback_voices=None):
        ordered = []
        for item in [voice, *(voices or [])]:
            item = str(item).strip()
            if not item or item in ordered:
                continue
            if item in BLOCKED_VOICES:
                log.info(f"[TTS] Голос {item} отключён: недоступен.")
                continue
            ordered.append(item)

        if fallback_voices is None:
            fallback_voices = (
                FALLBACK_VOICES
                if self.gender == "male"
                else FEMALE_FALLBACK_VOICES
            )
        for item in fallback_voices:
            item = str(item).strip()
            if item and item not in ordered and item not in BLOCKED_VOICES:
                ordered.append(item)
        return ordered

    def configure(
        self,
        voice=None,
        voices=None,
        pitch=None,
        rate=None,
        gender=None,
        fallback_voices=None,
    ):
        """Меняет голос на лету (смена персонажа без перезапуска)."""

        if gender is not None:
            self.gender = _normalize_gender(gender)
        if voice is not None:
            self.voice = voice
        if pitch is not None:
            self.pitch = pitch
        if rate is not None:
            self.rate_value = rate
            self.rate = self._convert_rate(rate)
        self.voices = self._build_chain(
            self.voice,
            voices,
            fallback_voices,
        )
        self._voice_failures.clear()
        log.info(
            f"[TTS] Персонаж обновлён: голоса {', '.join(self.voices)}, "
            f"пол {self.gender}."
        )

    def _convert_rate(self, rate: int) -> str:
        difference = rate - 175
        percent = int(difference / 175 * 100)

        percent = max(-50, min(50, percent))

        return f"{percent:+d}%"

    def _resolve_device(self):
        if not self.output_device:
            return None
        try:
            devices = sd.query_devices()
            wanted = str(self.output_device).strip().lower()
            for index, device in enumerate(devices):
                name = str(device.get("name", "")).lower()
                if wanted == str(index) or wanted in name:
                    return index
            log.info(
                f"[TTS] Устройство {self.output_device!r} не найдено, "
                "используется устройство по умолчанию."
            )
        except Exception as error:
            log.info(f"[TTS] Не удалось выбрать устройство: {error}")
        return None

    def _voices_to_try(self):
        now = time.monotonic()
        usable = [
            voice
            for voice in self.voices
            if self._voice_failures.get(voice, 0) <= now
        ]
        if usable:
            return usable
        log.info(
            "[TTS] Все голоса недавно падали; "
            "пропускаю Edge до истечения паузы."
        )
        return []

    def _mark_voice_failed(self, voice):
        self._voice_failures[voice] = (
            time.monotonic() + VOICE_FAILURE_TTL
        )

    def _play_pcm(self, process, result):
        try:
            with sd.RawOutputStream(
                samplerate=self.sample_rate,
                channels=self.channels,
                dtype="int16",
                blocksize=1024,
                device=self._resolve_device(),
            ) as stream:
                while not self._stop_event.is_set():
                    if process.stdout is None or process.stdout.closed:
                        break
                    try:
                        data = process.stdout.read(4096)
                    except (ValueError, OSError):
                        break

                    if not data:
                        break

                    stream.write(data)
                    result["bytes"] += len(data)

        except Exception as error:
            result["error"] = error
            log.info(f"[TTS AUDIO ERROR] {error}")

    def _spawn_ffmpeg(self):
        process = subprocess.Popen(
            [
                self.ffmpeg,
                "-loglevel", "error",
                "-probesize", "32k",
                "-analyzeduration", "0",
                "-i", "pipe:0",
                "-f", "s16le",
                "-ar", str(self.sample_rate),
                "-ac", str(self.channels),
                "pipe:1",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
            **_hidden_window_kwargs(),
        )
        with self._process_lock:
            self._process = process
        return process

    def _close_process(self, process, close_stdout=True):
        try:
            if process.stdin and not process.stdin.closed:
                process.stdin.close()
        except Exception:
            pass
        try:
            process.wait(timeout=10)
        except Exception:
            try:
                process.kill()
            except Exception:
                pass
        if close_stdout:
            try:
                if process.stdout and not process.stdout.closed:
                    process.stdout.close()
            except Exception:
                pass
        with self._process_lock:
            if self._process is process:
                self._process = None

    async def _stream_sentence(self, sentence: str, voice: str):
        """Озвучивает весь текст: edge-tts -> ffmpeg -> PCM.

        Один WebSocket и один ffmpeg на фразу дают непрерывную
        речь без пауз между предложениями.
        """

        # edge-tts тянет за собой ~0.8 с импорта; грузим только
        # при первой реальной озвучке.
        import edge_tts

        started = time.monotonic()
        first_audio_at = None
        process = self._spawn_ffmpeg()
        played = {"bytes": 0, "error": None}
        write_queue = queue.Queue(maxsize=32)

        def writer():
            while True:
                item = write_queue.get()
                if item is None:
                    return
                try:
                    process.stdin.write(item)
                    process.stdin.flush()
                except (BrokenPipeError, OSError, ValueError):
                    return

        player_thread = threading.Thread(
            target=self._play_pcm,
            args=(process, played),
            daemon=True,
        )
        player_thread.start()
        writer_thread = threading.Thread(
            target=writer,
            name="JARVIS-TTS-Pipe",
            daemon=True,
        )
        writer_thread.start()

        try:
            communicate = edge_tts.Communicate(
                text=sentence,
                voice=voice,
                rate=self.rate,
                volume="+0%",
                pitch=self.pitch,
                connect_timeout=6,
                receive_timeout=20,
            )

            async for chunk in communicate.stream():
                if self._stop_event.is_set():
                    break
                if chunk["type"] != "audio":
                    continue

                audio_data = chunk["data"]
                if not audio_data:
                    continue

                if first_audio_at is None:
                    first_audio_at = time.monotonic() - started
                    log.info(
                        f"[TTS] Первое аудио через "
                        f"{first_audio_at:.2f} с (голос {voice})."
                    )

                pushed = False
                while not pushed:
                    if self._stop_event.is_set():
                        break
                    try:
                        write_queue.put(audio_data, timeout=0.25)
                        pushed = True
                    except queue.Full:
                        continue
                if self._stop_event.is_set():
                    break

        finally:
            # Сначала дожидаемся, пока writer допишет в stdin ffmpeg все
            # поставленные в очередь чанки, и только потом закрываем pipe.
            # Иначе EOF уходит в ffmpeg раньше времени и хвост фразы
            # обрезается (речь обрывается на середине).
            if (
                writer_thread.is_alive()
                and not self._stop_event.is_set()
                and player_thread.is_alive()
            ):
                while writer_thread.is_alive():
                    if (
                        self._stop_event.is_set()
                        or not player_thread.is_alive()
                    ):
                        break
                    try:
                        write_queue.put(None, timeout=0.2)
                        break
                    except queue.Full:
                        continue
            if self._stop_event.is_set() or not player_thread.is_alive():
                try:
                    process.kill()
                except Exception:
                    pass
            while writer_thread.is_alive():
                if (
                    self._stop_event.is_set()
                    or not player_thread.is_alive()
                ):
                    break
                writer_thread.join(timeout=0.2)
            if writer_thread.is_alive():
                try:
                    process.kill()
                except Exception:
                    pass
                writer_thread.join(timeout=2.0)
            self._close_process(process, close_stdout=False)
            player_thread.join(timeout=10)
            try:
                if process.stdout and not process.stdout.closed:
                    process.stdout.close()
            except Exception:
                pass

        if (
            not self._stop_event.is_set()
            and played["bytes"] == 0
            and played["error"] is not None
        ):
            raise RuntimeError(f"аудиовыход: {played['error']}")

    async def _speak_async(self, text: str, voice: str, progress=None):
        await self._stream_sentence(text, voice)
        if progress is not None:
            progress["done"] = 1

    def stop(self):
        """Прерывает текущее воспроизведение (barge-in)."""

        self._stop_event.set()
        with self._process_lock:
            process = self._process
        if process is not None:
            try:
                process.kill()
            except Exception:
                pass

    def _speak_offline(self, text: str) -> bool:
        try:
            import pyttsx3
        except Exception:
            log.info("[TTS] pyttsx3 не установлен.")
            return False
        try:
            engine = pyttsx3.init()
            engine.setProperty("rate", int(self.rate_value or 175))
            chosen = None
            for voice in engine.getProperty("voices") or []:
                if not _is_offline_voice_of_gender(voice, self.gender):
                    continue
                if not _is_russian_voice(voice):
                    continue
                chosen = voice
                break
            if chosen is None:
                log.info(
                    f"[TTS] Русский офлайн-голос ({self.gender}) "
                    "не найден; другой пол не используется."
                )
                return False
            engine.setProperty("voice", chosen.id)
            log.info(
                f"[TTS] Офлайн-голос: "
                f"{getattr(chosen, 'name', chosen.id)}"
            )
            state = {"done": threading.Event(), "ok": False, "error": None}

            def run_engine():
                try:
                    engine.say(text)
                    engine.runAndWait()
                    state["ok"] = True
                except Exception as error:
                    state["error"] = error
                finally:
                    state["done"].set()

            worker = threading.Thread(
                target=run_engine,
                name="JARVIS-TTS-Offline",
                daemon=True,
            )
            worker.start()
            max_wait = min(180.0, max(15.0, len(text) / 10.0 + 10.0))
            deadline = time.monotonic() + max_wait
            while not state["done"].wait(timeout=0.1):
                if self._stop_event.is_set():
                    try:
                        engine.stop()
                    except Exception:
                        pass
                    log.info("[TTS] Офлайн-синтез прерван.")
                    return True
                if time.monotonic() >= deadline:
                    try:
                        engine.stop()
                    except Exception:
                        pass
                    log.info(
                        f"[TTS OFFLINE ERROR] pyttsx3 не завершился "
                        f"за {max_wait:.0f} с."
                    )
                    return False
            if state["error"] is not None:
                raise state["error"]
            if state["ok"]:
                log.info("[TTS] Офлайн-синтез выполнен.")
                return True
            return False
        except Exception as error:
            log.info(f"[TTS OFFLINE ERROR] {error}")
            return False

    SPEAK_LOCK_TIMEOUT = 20.0

    def speak(self, text: str) -> bool:
        # Один синтез за раз: звонок на ПК может прийти, пока ассистент
        # ещё договаривает финальный ответ.
        if not self._speak_lock.acquire(timeout=self.SPEAK_LOCK_TIMEOUT):
            raise TimeoutError("озвучка занята предыдущей репликой")
        try:
            return self._speak_locked(text)
        finally:
            self._speak_lock.release()

    def _speak_locked(self, text: str) -> bool:
        text = clean_for_speech(text)

        if not text:
            return True

        self._stop_event.clear()
        log.info(f"[TTS] Говорю: {text}")

        for voice in self._voices_to_try():
            if self._stop_event.is_set():
                log.info("[TTS] Воспроизведение прервано.")
                return True
            started = time.monotonic()
            try:
                asyncio.run(self._speak_async(text, voice))
                if self._stop_event.is_set():
                    log.info("[TTS] Воспроизведение прервано.")
                    return True
                self._voice_failures.pop(voice, None)
                log.info(
                    f"[TTS] Готово за "
                    f"{time.monotonic() - started:.1f} с "
                    f"(голос {voice})."
                )
                return True

            except Exception as error:
                if self._stop_event.is_set():
                    log.info("[TTS] Воспроизведение прервано.")
                    return True
                elapsed = time.monotonic() - started
                self._mark_voice_failed(voice)
                log.info(
                    f"[TTS] Голос {voice} недоступен за "
                    f"{elapsed:.1f} с "
                    f"({type(error).__name__}: {error})."
                )

        if self.offline_fallback:
            log.info("[TTS] Пробую офлайн-синтез.")
            if self._speak_offline(text):
                return True

        log.info("[TTS ERROR] Облачная озвучка недоступна.")
        return False
