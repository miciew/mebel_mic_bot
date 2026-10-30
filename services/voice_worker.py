"""Изолированный CPU-процесс; аудио и распознанный текст не пишутся на диск."""
import io


class InvalidVoice(ValueError):
    pass


def decode_voice(data, max_seconds):
    import av
    import numpy as np

    chunks, duration = [], 0.0
    try:
        with av.open(io.BytesIO(data)) as container:
            resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
            for frame in container.decode(audio=0):
                if not frame.sample_rate:
                    raise InvalidVoice("Не удалось прочитать голосовое сообщение.")
                duration += frame.samples / frame.sample_rate
                if duration > max_seconds + 0.1:
                    raise InvalidVoice(f"Голосовое сообщение должно быть не длиннее {max_seconds} секунд.")
                chunks.extend(item.to_ndarray().flatten() for item in resampler.resample(frame))
            chunks.extend(item.to_ndarray().flatten() for item in resampler.resample(None))
    except InvalidVoice:
        raise
    except Exception:
        raise InvalidVoice("Не удалось прочитать голосовое сообщение. Запишите его заново.") from None
    if not chunks or duration < 0.2:
        raise InvalidVoice("Голосовое сообщение слишком короткое. Повторите запись.")
    return np.concatenate(chunks).astype(np.float32) / 32768.0


def transcribe(model, audio):
    segments, _ = model.transcribe(audio, language="ru", beam_size=5, vad_filter=True,
                                   condition_on_previous_text=False,
                                   initial_prompt="Мебельный магазин. Избранное. Главное меню. Каталог. Поиск мебели. "
                                                  "Админка. Доставка. Условия рассрочки. Менеджер. Мои подборки.")
    text = " ".join(segment.text.strip() for segment in segments if segment.no_speech_prob < 0.6).strip()
    if not text:
        raise InvalidVoice("Не удалось разобрать речь. Повторите запись или напишите текстом.")
    if len(text) > 2000:
        raise InvalidVoice("Слишком длинный запрос. Запишите более короткое сообщение.")
    return text


def run_worker(connection, settings):
    model = None
    try:
        while True:
            data = connection.recv()
            try:
                audio = decode_voice(data, settings["max_seconds"])
                if model is None:
                    from faster_whisper import WhisperModel
                    model = WhisperModel(settings["model"], device="cpu", compute_type="int8",
                                         cpu_threads=settings["threads"], download_root=settings["cache"],
                                         local_files_only=True)
                connection.send(("ok", transcribe(model, audio)))
            except InvalidVoice as error:
                connection.send(("invalid", str(error)))
            except Exception as error:
                connection.send(("error", type(error).__name__))
    except (EOFError, BrokenPipeError, OSError):
        pass
    finally:
        connection.close()
