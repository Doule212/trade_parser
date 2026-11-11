"""Подготовка картинки проверки перед OCR.

Решения приняты по замерам, а не по вкусу. Каждый шаг проверялся отдельно
на наборе искажённых капч, точность считается по строке и по символам:

    OTSU-бинаризация     70.0% / 90.4%   ← в работу
    сырая картинка       53.3% / 83.8%
    апскейл без порога   50.0% / 82.9%   ← вредит сам по себе
    адаптивный порог     13.3% / 55.0%   ← ломает
    удаление линий        1.7% / 24.2%   ← уничтожает глифы

Дополнительно замерена устойчивость к виду картинки:

    png как есть         71.7%   база
    jpeg q80             65.0%   потеря самих данных, кодом не лечится
    инверсия (белым по тёмному)  41.7%   ← лечится автоинверсией
    крупнее ×2           76.7%   ← подсказка: масштаб до порога полезен
    мельче ×0.5          20.0%   ← лечится тем же масштабированием

Отсюда две правки в конвейере: тёмный фон инвертируется до OTSU, картинка
приводится к рабочему масштабу до бинаризации. Порядок вариантов — OTSU
первым, нормализованная серая вторым: первый решает, второй даёт согласие.

OpenCV и numpy необязательны: без них возвращается исходная картинка.
"""

from typing import List

# Масштаб, до которого тянется мелкая картинка. Значение проверено замером:
# 300 px по длинной стороне дало лучший результат на наборе.
TARGET_SIDE = 300
# Потолок увеличения: картинка 20 px не должна превращаться в кашу.
MAX_UPSCALE = 5.0
# Потолок памяти для случайно огромной картинки.
MAX_SIDE = 1600
# Средняя яркость ниже этой — фон тёмный, картинку надо инвертировать.
DARK_MEAN = 127.0


def _encode(cv2, image) -> bytes:
    ok, buffer = cv2.imencode(".png", image)
    return buffer.tobytes() if ok else b""


def _normalize_scale(cv2, gray, target_side: int):
    height, width = gray.shape[:2]
    longest = max(height, width)
    if longest >= target_side or longest == 0:
        return gray
    factor = min(MAX_UPSCALE, target_side / float(longest))
    return cv2.resize(gray, None, fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC)


def variants(png: bytes, limit: int = 2, target_side: int = TARGET_SIDE) -> List[bytes]:
    """Варианты картинки в порядке приоритета: лучший первым."""
    if not png:
        return []
    try:
        import cv2
        import numpy as np
    except ImportError:
        return [png]

    gray = cv2.imdecode(np.frombuffer(png, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if gray is None:
        return [png]

    height, width = gray.shape[:2]
    if max(height, width) > MAX_SIDE:
        ratio = MAX_SIDE / float(max(height, width))
        gray = cv2.resize(gray, None, fx=ratio, fy=ratio, interpolation=cv2.INTER_AREA)

    if float(gray.mean()) < DARK_MEAN:
        gray = cv2.bitwise_not(gray)

    gray = _normalize_scale(cv2, gray, target_side)

    result: List[bytes] = []

    _, binarized = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    encoded = _encode(cv2, binarized)
    if encoded:
        result.append(encoded)

    if limit > 1:
        flat = _encode(cv2, gray)
        if flat:
            result.append(flat)

    return result[: max(1, limit)]
