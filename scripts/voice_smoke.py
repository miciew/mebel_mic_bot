"""Проверка реального локального движка: python -m scripts.voice_smoke recording.ogg."""
import argparse
import asyncio
from pathlib import Path
import time

from services.voice_transcription import MAX_VOICE_BYTES, VoiceTranscriber


async def check(paths):
    service = VoiceTranscriber.from_config()
    try:
        for path in paths:
            with Path(path).open("rb") as source:
                data = source.read(MAX_VOICE_BYTES + 1)
            started = time.monotonic()
            text = await service.recognize(data)
            print(f"{Path(path).name}: {text} ({time.monotonic() - started:.1f}s)")
    finally:
        await service.close()


def main():
    parser = argparse.ArgumentParser(description="Проверить локальное распознавание без Telegram и записи в CRM")
    parser.add_argument("audio", nargs="+")
    args = parser.parse_args()
    asyncio.run(check(args.audio))


if __name__ == "__main__":
    main()
