import io
import uuid
import warnings
from contextlib import suppress

from PIL import Image, ImageOps, UnidentifiedImageError

from .db import PHOTOS

LIMIT = 6 * 1024 * 1024


def stage_photo(upload):
    if not getattr(upload, "filename", ""):
        return None
    data = upload.file.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ValueError("药品照片最大支持 6 MB。")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as img:
                if img.format not in ("JPEG", "PNG", "WEBP") or img.width * img.height > 24000000:
                    raise ValueError("请上传不超过 2400 万像素的 JPG、PNG 或 WebP 图片。")
                img.thumbnail((1400, 1400))
                photo = ImageOps.exif_transpose(img).convert("RGB")
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise ValueError("无法读取照片，请使用 JPG、PNG 或 WebP 格式。")

    staged = PHOTOS / (uuid.uuid4().hex + ".tmp")
    try:
        photo.save(staged, "JPEG", quality=85)
    except BaseException:
        with suppress(FileNotFoundError):
            staged.unlink()
        raise
    finally:
        photo.close()
    return staged
