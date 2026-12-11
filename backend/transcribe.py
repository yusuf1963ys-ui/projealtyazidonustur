"""faster-whisper ile düşük bellekli, zaman damgalı ve kısa parçalı altyazı üretme modülü."""

import os

os.environ["HF_HUB_DISABLE_XET"] = "1"

import gc
from pathlib import Path
import re
import threading
from typing import Any, Callable

import ctranslate2
from faster_whisper import WhisperModel

BASE_DIR = Path(__file__).resolve().parent.parent
MODELS_DIR = BASE_DIR / "models"

ALLOWED_MODEL_SIZES = {"base", "small", "medium"}
DEFAULT_MODEL_SIZE = "small"

MAX_UNPUNCTUATED_WORDS = 25
MIN_PAUSE_SPLIT_INDEX = 8
MIN_PAUSE_TAIL_WORDS = 6
SENTENCE_END_PUNCTUATION = (".", "?", "!")
SOFT_PAUSE_PUNCTUATION = (",", ";", ":", "…")
TRAILING_WRAPPERS = "\"'”’»)]}"

MEMORY_ERROR_MARKERS = ("mkl_malloc", "failed to allocate", "out of memory")
MEDIUM_FALLBACK_NOTICE = (
    "Boş RAM yetersiz olduğu için Dengeli (small) model ile devam edildi."
)

_model_lock = threading.Lock()
_model_cache: dict[str, WhisperModel] = {}


class TranscriptionError(RuntimeError):
    """Altyazı (transkripsiyon) işlemi sırasında oluşan hataları temsil eder."""


class TranscriptionCancelledError(RuntimeError):
    """Altyazı işlemi kullanıcı tarafından iptal edildiğinde fırlatılır."""


def normalize_model_size(model_size: str | None) -> str:
    """İzin verilen model boyutlarından birini döndürür; geçersizse 'small' seçer."""
    cleaned = (model_size or "").strip().lower()
    if cleaned in ALLOWED_MODEL_SIZES:
        return cleaned
    return DEFAULT_MODEL_SIZE


def _has_usable_cuda() -> bool:
    """Sistemde kullanılabilir bir CUDA GPU olup olmadığını kontrol eder."""
    try:
        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False


def _is_memory_error(exc: BaseException | None) -> bool:
    """Hatanın veya kök nedeninin RAM/bellek yetersizliği olup olmadığını kontrol eder."""
    seen: set[int] = set()
    current = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, MemoryError):
            return True
        message = str(current).lower()
        if any(marker in message for marker in MEMORY_ERROR_MARKERS):
            return True
        current = current.__cause__ or current.__context__
    return False


def _clear_cache_locked() -> None:
    """Önbellekteki eski modeli bellekten boşaltıp çöp toplayıcıyı çalıştırır."""
    if not _model_cache:
        return

    for model in _model_cache.values():
        inner = getattr(model, "model", None)
        if inner is not None and hasattr(inner, "unload_model"):
            try:
                inner.unload_model()
            except Exception:
                pass
    _model_cache.clear()
    gc.collect()


def unload_model() -> None:
    """Önbellekteki Whisper modelini bellekten tamamen boşaltır."""
    with _model_lock:
        _clear_cache_locked()


# Geriye dönük uyumluluk takma adı
release_models = unload_model


def _load_cpu_model(safe_size: str) -> WhisperModel:
    """CPU üzerinde düşük bellek ayarlarıyla WhisperModel yükler."""
    cpu_threads = min(4, os.cpu_count() or 4)
    return WhisperModel(
        safe_size,
        device="cpu",
        compute_type="int8",
        cpu_threads=cpu_threads,
        num_workers=1,
        download_root=str(MODELS_DIR),
    )


def _get_model(model_size: str = DEFAULT_MODEL_SIZE) -> WhisperModel:
    """Yalnızca en son kullanılan tek modeli önbellekte tutarak yükler."""
    safe_size = normalize_model_size(model_size)
    MODELS_DIR.mkdir(parents=True, exist_ok=True)

    with _model_lock:
        if safe_size in _model_cache:
            return _model_cache[safe_size]

        # Farklı bir model istendiğinde önce eski modeli tamamen bellekten boşalt
        _clear_cache_locked()

        if _has_usable_cuda():
            try:
                model = WhisperModel(
                    safe_size,
                    device="cuda",
                    compute_type="int8_float16",
                    num_workers=1,
                    download_root=str(MODELS_DIR),
                )
                _model_cache[safe_size] = model
                return model
            except Exception:
                # CUDA başlatılamazsa sessizce düşük bellekli CPU + int8 ayarına geç
                pass

        try:
            model = _load_cpu_model(safe_size)
            _model_cache[safe_size] = model
            return model
        except Exception as exc:
            raise TranscriptionError(f"Whisper modeli yüklenemedi: {exc}") from exc


def _join_word_tokens(words: list[Any]) -> str:
    """Kelime parçalarını doğal boşlukları koruyarak okunaklı metne birleştirir."""
    raw_text = "".join(getattr(word, "word", "") or "" for word in words)
    return re.sub(r"\s+", " ", raw_text).strip()


def _ends_with_sentence_punctuation(token: str) -> bool:
    stripped = (token or "").strip().rstrip(TRAILING_WRAPPERS)
    return bool(stripped) and stripped.endswith(SENTENCE_END_PUNCTUATION)


def _ends_with_soft_pause_punctuation(token: str) -> bool:
    stripped = (token or "").strip().rstrip(TRAILING_WRAPPERS)
    return bool(stripped) and stripped.endswith(SOFT_PAUSE_PUNCTUATION)


def _find_best_pause_split_index(words: list[Any]) -> int:
    """Noktalama olmadan aşırı uzayan cümlede en uzun duraklama noktasının indeksini bulur."""
    start_idx = min(MIN_PAUSE_SPLIT_INDEX, max(0, len(words) // 3))
    end_idx = max(start_idx, len(words) - MIN_PAUSE_TAIL_WORDS - 1)

    best_idx = len(words) // 2
    best_score = -1.0

    for idx in range(start_idx, end_idx + 1):
        current_end = float(words[idx].end)
        next_start = float(words[idx + 1].start)
        pause_gap = max(0.0, next_start - current_end)
        soft_bonus = 0.15 if _ends_with_soft_pause_punctuation(getattr(words[idx], "word", "") or "") else 0.0
        score = pause_gap + soft_bonus

        if score > best_score:
            best_score = score
            best_idx = idx

    return best_idx


def _split_segment_into_readable_chunks(
    segment: Any,
    max_unpunctuated_words: int = MAX_UNPUNCTUATED_WORDS,
) -> list[dict[str, Any]]:
    """Kelime zaman damgalarıyla tam cümle bütünlüğünü koruyarak (., ?, !) bölme yapar."""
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

    def emit_words(words_slice: list[Any]) -> None:
        if not words_slice:
            return
        chunk_text = _join_word_tokens(words_slice)
        if not chunk_text:
            return
        start_val = round(float(words_slice[0].start), 3)
        end_val = round(max(float(words_slice[-1].end), start_val), 3)
        chunks.append(
            {
                "start": start_val,
                "end": end_val,
                "text": chunk_text,
            }
        )

    for word in valid_words:
        current_words.append(word)
        word_text = getattr(word, "word", "") or ""

        if _ends_with_sentence_punctuation(word_text):
            emit_words(current_words)
            current_words.clear()
            continue

        # Noktalama olmadan aşırı uzun tek parça birikirse en uygun duraklamadan böl
        if len(current_words) > max_unpunctuated_words:
            split_idx = _find_best_pause_split_index(current_words)
            emit_words(current_words[: split_idx + 1])
            current_words = current_words[split_idx + 1 :]

    emit_words(current_words)
    return chunks


def _run_with_model(
    audio_path: Path,
    lang_code: str | None,
    model_size: str,
    cancel_check: Callable[[], bool] | None = None,
) -> list[dict[str, Any]]:
    """Belirtilen model boyutuyla transkripsiyonu çalıştırır."""
    if cancel_check and cancel_check():
        raise TranscriptionCancelledError("İşlem kullanıcı tarafından iptal edildi.")

    model = _get_model(model_size=model_size)

    if cancel_check and cancel_check():
        raise TranscriptionCancelledError("İşlem kullanıcı tarafından iptal edildi.")

    raw_segments, _info = model.transcribe(
        str(audio_path),
        language=lang_code,
        vad_filter=True,
        word_timestamps=True,
    )
    segments: list[dict[str, Any]] = []
    for segment in raw_segments:
        if cancel_check and cancel_check():
            raise TranscriptionCancelledError("İşlem kullanıcı tarafından iptal edildi.")
        segments.extend(_split_segment_into_readable_chunks(segment))
    return segments


def transcribe_audio(
    wav_path: str | Path,
    source_lang: str,
    model_size: str = DEFAULT_MODEL_SIZE,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Verilen WAV dosyasını yazıya döker; (segmentler, uyarı_notu) ikilisini döndürür."""
    audio_path = Path(wav_path)
    if not audio_path.exists():
        raise TranscriptionError("Altyazı çıkarılacak WAV ses dosyası bulunamadı.")

    if cancel_check and cancel_check():
        raise TranscriptionCancelledError("İşlem kullanıcı tarafından iptal edildi.")

    lang_code = (source_lang or "").strip().lower() or None
    safe_model_size = normalize_model_size(model_size)

    try:
        segments = _run_with_model(
            audio_path=audio_path,
            lang_code=lang_code,
            model_size=safe_model_size,
            cancel_check=cancel_check,
        )
        return segments, None
    except TranscriptionCancelledError:
        raise
    except Exception as exc:
        # medium modelinde bellek yetersizliği oluşursa otomatik olarak small modele düş
        if safe_model_size == "medium" and _is_memory_error(exc):
            if cancel_check and cancel_check():
                raise TranscriptionCancelledError(
                    "İşlem kullanıcı tarafından iptal edildi."
                ) from exc

            unload_model()
            try:
                fallback_segments = _run_with_model(
                    audio_path=audio_path,
                    lang_code=lang_code,
                    model_size="small",
                    cancel_check=cancel_check,
                )
                return fallback_segments, MEDIUM_FALLBACK_NOTICE
            except TranscriptionCancelledError:
                raise
            except TranscriptionError:
                raise
            except Exception as fallback_exc:
                raise TranscriptionError(
                    f"Dengeli (small) model ile yedek transkripsiyon başarısız oldu: {fallback_exc}"
                ) from fallback_exc

        if isinstance(exc, TranscriptionError):
            raise
        raise TranscriptionError(
            f"Ses yazıya dönüştürülürken hata oluştu: {exc}"
        ) from exc
