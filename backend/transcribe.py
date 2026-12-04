"""faster-whisper ile WAV ses dosyasından zaman damgalı ve kısa parçalı altyazı üretme modülü."""

import os

os.environ["HF_HUB_DISABLE_XET"] = "1"

import gc
from pathlib import Path
import re
import threading
from typing import Any

import ctranslate2
from faster_whisper import WhisperModel

BASE_DIR = Path(__file__).resolve().parent.parent
MODELS_DIR = BASE_DIR / "models"

ALLOWED_MODEL_SIZES = {"base", "small", "medium"}
DEFAULT_MODEL_SIZE = "small"

MAX_WORDS_PER_CHUNK = 10
PUNCTUATION_BREAK_MIN_WORDS = 5
BREAK_PUNCTUATION = (".", ",", "?", "!", ";", ":", "…")
TRAILING_WRAPPERS = "\"'”’»)]}"

_model_lock = threading.Lock()
_model_cache: dict[tuple[str, str, str], WhisperModel] = {}


class TranscriptionError(RuntimeError):
    """Altyazı (transkripsiyon) işlemi sırasında oluşan hataları temsil eder."""


def normalize_model_size(model_size: str | None) -> str:
    """İzin verilen model boyutlarından birini döndürür; geçersizse 'small' seçer."""
    cleaned = (model_size or "").strip().lower()
    if cleaned in ALLOWED_MODEL_SIZES:
        return cleaned
    return DEFAULT_MODEL_SIZE


def _detect_device_and_compute_type() -> tuple[str, str]:
    """CUDA destekliyorsa GPU, aksi halde CPU int8 yapılandırmasını seçer."""
    try:
        if ctranslate2.get_cuda_device_count() > 0:
            return "cuda", "float16"
    except Exception:
        pass
    return "cpu", "int8"


def _evict_other_models_locked(keep_key: tuple[str, str, str]) -> None:
    """Farklı bir model seçildiğinde RAM tasarrufu için önceki önbellek girdilerini boşaltır."""
    keys_to_remove = [key for key in _model_cache if key != keep_key]
    if not keys_to_remove:
        return

    for key in keys_to_remove:
        model = _model_cache.pop(key, None)
        inner = getattr(model, "model", None)
        if inner is not None and hasattr(inner, "unload_model"):
            try:
                inner.unload_model()
            except Exception:
                pass
    gc.collect()


def _get_model(model_size: str = DEFAULT_MODEL_SIZE) -> WhisperModel:
    """Whisper modelini modül düzeyinde önbelleğe alarak yükler."""
    safe_size = normalize_model_size(model_size)
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    device, compute_type = _detect_device_and_compute_type()
    cache_key = (safe_size, device, compute_type)

    with _model_lock:
        if cache_key in _model_cache:
            return _model_cache[cache_key]

        _evict_other_models_locked(cache_key)

        try:
            model_kwargs: dict[str, Any] = {
                "device": device,
                "compute_type": compute_type,
                "download_root": str(MODELS_DIR),
            }
            if device == "cpu":
                model_kwargs["cpu_threads"] = 2

            model = WhisperModel(safe_size, **model_kwargs)
            _model_cache[cache_key] = model
            return model
        except Exception as exc:
            # CUDA kitaplıkları eksikse otomatik olarak CPU int8 moduna düş.
            if device != "cpu":
                fallback_key = (safe_size, "cpu", "int8")
                if fallback_key in _model_cache:
                    return _model_cache[fallback_key]
                _evict_other_models_locked(fallback_key)
                try:
                    model = WhisperModel(
                        safe_size,
                        device="cpu",
                        compute_type="int8",
                        cpu_threads=2,
                        download_root=str(MODELS_DIR),
                    )
                    _model_cache[fallback_key] = model
                    return model
                except Exception as fallback_exc:
                    raise TranscriptionError(
                        f"Whisper modeli yüklenemedi: {fallback_exc}"
                    ) from fallback_exc

            raise TranscriptionError(f"Whisper modeli yüklenemedi: {exc}") from exc


def release_models() -> None:
    """Önbellekteki Whisper modellerini bellekten boşaltır."""
    with _model_lock:
        for model in _model_cache.values():
            inner = getattr(model, "model", None)
            if inner is not None and hasattr(inner, "unload_model"):
                try:
                    inner.unload_model()
                except Exception:
                    pass
        _model_cache.clear()
    gc.collect()


def _join_word_tokens(words: list[Any]) -> str:
    """Kelime parçalarını doğal boşlukları koruyarak okunaklı metne birleştirir."""
    raw_text = "".join(getattr(word, "word", "") or "" for word in words)
    return re.sub(r"\s+", " ", raw_text).strip()


def _ends_with_break_punctuation(token: str) -> bool:
    stripped = (token or "").strip().rstrip(TRAILING_WRAPPERS)
    return bool(stripped) and stripped.endswith(BREAK_PUNCTUATION)


def _split_segment_into_readable_chunks(
    segment: Any,
    max_words: int = MAX_WORDS_PER_CHUNK,
    punctuation_min_words: int = PUNCTUATION_BREAK_MIN_WORDS,
) -> list[dict[str, Any]]:
    """Uzun segmentleri kelime zaman damgalarını kullanarak kısa altyazı parçalarına böler."""
    raw_words = getattr(segment, "words", None) or []
    valid_words = [
        word
        for word in raw_words
        if (getattr(word, "word", "") or "").strip()
    ]

    if not valid_words:
        text = (getattr(segment, "text", "") or "").strip()
        if not text:
            return []
        start_val = round(float(segment.start), 3)
        end_val = round(max(float(segment.end), start_val), 3)
        return [{"start": start_val, "end": end_val, "text": text}]

    chunks: list[dict[str, Any]] = []
    current_words: list[Any] = []

    def flush_chunk() -> None:
        if not current_words:
            return
        chunk_text = _join_word_tokens(current_words)
        if not chunk_text:
            current_words.clear()
            return
        start_val = round(float(current_words[0].start), 3)
        end_val = round(max(float(current_words[-1].end), start_val), 3)
        chunks.append(
            {
                "start": start_val,
                "end": end_val,
                "text": chunk_text,
            }
        )
        current_words.clear()

    for word in valid_words:
        current_words.append(word)
        word_count = len(current_words)
        word_text = getattr(word, "word", "") or ""

        should_break_limit = word_count >= max_words
        should_break_punctuation = (
            word_count >= punctuation_min_words
            and _ends_with_break_punctuation(word_text)
        )

        if should_break_limit or should_break_punctuation:
            flush_chunk()

    flush_chunk()
    return chunks


def transcribe_audio(
    wav_path: str | Path,
    source_lang: str,
    model_size: str = DEFAULT_MODEL_SIZE,
) -> list[dict[str, Any]]:
    """Verilen WAV dosyasını faster-whisper ile yazıya döküp kısa segment listesi döndürür."""
    audio_path = Path(wav_path)
    if not audio_path.exists():
        raise TranscriptionError("Altyazı çıkarılacak WAV ses dosyası bulunamadı.")

    lang_code = (source_lang or "").strip().lower() or None
    safe_model_size = normalize_model_size(model_size)
    model = _get_model(model_size=safe_model_size)

    try:
        raw_segments, _info = model.transcribe(
            str(audio_path),
            language=lang_code,
            vad_filter=True,
            word_timestamps=True,
        )
        segments: list[dict[str, Any]] = []
        for segment in raw_segments:
            segments.extend(_split_segment_into_readable_chunks(segment))
        return segments
    except TranscriptionError:
        raise
    except Exception as exc:
        raise TranscriptionError(
            f"Ses yazıya dönüştürülürken hata oluştu: {exc}"
        ) from exc
