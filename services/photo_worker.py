"""DINOv2 загружается только в отдельном процессе, без Telegram и доступа к каталогу."""
import io
import warnings

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 25_000_000
PREPROCESS_VERSION = "cls-l2-exif-rgb-v1"


class InvalidPhoto(ValueError):
    pass


def read_image(data):
    if not data or len(data) > MAX_IMAGE_BYTES:
        raise InvalidPhoto("Отправьте фотографию размером до 10 МБ.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as picture:
                if picture.format not in ("JPEG", "MPO", "PNG", "WEBP"):
                    raise InvalidPhoto("Нужна фотография JPEG, PNG или WEBP.")
                if getattr(picture, "is_animated", False) and picture.format != "MPO":
                    raise InvalidPhoto("Отправьте одну статичную фотографию.")
                if picture.width * picture.height > MAX_IMAGE_PIXELS:
                    raise InvalidPhoto("Слишком большое разрешение. Отправьте фото как фотографию Telegram.")
                return ImageOps.exif_transpose(picture).convert("RGB")
    except InvalidPhoto:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError,
            Image.DecompressionBombWarning):
        raise InvalidPhoto("Не удалось прочитать фото. Отправьте фотографию JPEG, PNG или WEBP.") from None


class Dinov2Encoder:
    def __init__(self, model, revision, cache, threads):
        import torch
        from transformers import AutoImageProcessor, AutoModel

        torch.set_num_threads(threads)
        self.torch = torch
        options = dict(revision=revision, cache_dir=cache, local_files_only=False)
        self.processor = AutoImageProcessor.from_pretrained(model, use_fast=False, **options)
        self.model = AutoModel.from_pretrained(model, use_safetensors=True, **options).to("cpu").eval()

    def encode(self, image):
        inputs = self.processor(images=image, return_tensors="pt")
        with self.torch.inference_mode():
            vector = self.model(**inputs).last_hidden_state[:, 0, :]
            vector = self.torch.nn.functional.normalize(vector, dim=-1)
        return vector[0].cpu().numpy().astype("<f4")


def run_worker(connection, settings):
    """Одно изображение за раз. Ошибки не раскрывают URL, токены или содержимое фото."""
    import signal
    # Ctrl+C обрабатывает основной процесс; он закрывает worker при завершении.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    encoder = None
    try:
        while True:
            data = connection.recv()
            if data is None:
                return
            try:
                image = read_image(data)
            except InvalidPhoto as error:
                connection.send(("invalid", str(error)))
                continue
            try:
                if encoder is None:
                    encoder = Dinov2Encoder(*settings)
                connection.send(("ok", encoder.encode(image)))
            except Exception as error:
                connection.send(("error", type(error).__name__))
            finally:
                image.close()
    except (EOFError, BrokenPipeError, OSError):
        pass
    finally:
        connection.close()
