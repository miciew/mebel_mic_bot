"""Скачать модель отдельно от polling: python -m scripts.prepare_voice_model."""
def main():
    from faster_whisper import WhisperModel
    from config import VOICE_MODEL, VOICE_MODEL_CACHE, VOICE_CPU_THREADS

    VOICE_MODEL_CACHE.mkdir(parents=True, exist_ok=True)
    WhisperModel(VOICE_MODEL, device="cpu", compute_type="int8", cpu_threads=VOICE_CPU_THREADS,
                 download_root=str(VOICE_MODEL_CACHE))
    print(f"Voice model ready: {VOICE_MODEL} (CPU int8)")


if __name__ == "__main__":
    main()
