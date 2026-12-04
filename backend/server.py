"""FastAPI yerel sunucu, statik arayüz sunumu, arka plan altyazı/çeviri görevleri."""

from pathlib import Path
import shutil
import tempfile
import threading
from typing import Any
import uuid

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend.audio import AudioExtractionError, extract_audio, get_video_duration
from backend.transcribe import (
    DEFAULT_MODEL_SIZE,
    TranscriptionError,
    normalize_model_size,
    release_models,
    transcribe_audio,
)
from backend.translate import (
    TranslationError,
    clean_word,
    translate_texts,
    translate_word,
)

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"
TEMP_DIR = BASE_DIR / "temp"

SUPPORTED_LANGUAGES = {"tr", "en", "de", "fr", "es"}
MAX_VIDEO_DURATION_SECONDS = 1800  # 30 dakika

jobs: dict[str, dict[str, Any]] = {}
jobs_lock = threading.Lock()

app = FastAPI(
    title="Çift Altyazı Dil Öğrenme API",
    version="1.1.0",
)


class WordTranslationRequest(BaseModel):
    word: str
    source_lang: str
    target_lang: str


def _update_job(job_id: str, **updates: Any) -> None:
    with jobs_lock:
        if job_id in jobs:
            jobs[job_id].update(updates)


def _cleanup_job_files(
    request_temp_dir: Path,
    video_path: Path,
    wav_path: Path,
) -> None:
    video_path.unlink(missing_ok=True)
    wav_path.unlink(missing_ok=True)
    shutil.rmtree(request_temp_dir, ignore_errors=True)


def _run_transcription_job(
    job_id: str,
    request_temp_dir: Path,
    video_path: Path,
    wav_path: Path,
    source_lang: str,
    target_lang: str,
    model_size: str,
) -> None:
    """Video işleme hattını arka plan iş parçacığında adım adım yürütür."""
    try:
        _update_job(
            job_id,
            status="processing",
            progress=10,
            step="Video süresi kontrol ediliyor...",
        )
        duration = get_video_duration(video_path)
        if duration > MAX_VIDEO_DURATION_SECONDS:
            _update_job(
                job_id,
                status="error",
                progress=10,
                step="Video süre sınırını aşıyor.",
                error="Video 30 dakikadan uzun olamaz.",
            )
            return

        _update_job(
            job_id,
            status="processing",
            progress=25,
            step="Videodan ses ayrıştırılıyor (FFmpeg)...",
        )
        extract_audio(video_path, wav_path)

        _update_job(
            job_id,
            status="processing",
            progress=55,
            step=f"Konuşmalar metne dönüştürülüyor (faster-whisper · {model_size})...",
        )
        segments = transcribe_audio(
            wav_path,
            source_lang=source_lang,
            model_size=model_size,
        )

        _update_job(
            job_id,
            status="processing",
            progress=85,
            step="Altyazılar hedef dile çevriliyor (Argos Translate)...",
        )
        if segments:
            source_texts = [seg["text"] for seg in segments]
            try:
                translations = translate_texts(
                    source_texts,
                    source_lang=source_lang,
                    target_lang=target_lang,
                )
            except TranslationError as exc:
                # Düşük RAM'li sistemlerde bellek yetmezse Whisper önbelleğini boşaltıp tekrar dene
                if "memory" in str(exc).lower() or "alloc" in str(exc).lower():
                    release_models()
                    translations = translate_texts(
                        source_texts,
                        source_lang=source_lang,
                        target_lang=target_lang,
                    )
                else:
                    raise

            translated_segments = [
                {
                    "start": seg["start"],
                    "end": seg["end"],
                    "text": seg["text"],
                    "translation": translated_text,
                }
                for seg, translated_text in zip(segments, translations)
            ]
        else:
            translated_segments = []

        _update_job(
            job_id,
            status="done",
            progress=100,
            step="Çift altyazı hazır.",
            segments=translated_segments,
            error=None,
        )
    except (AudioExtractionError, TranscriptionError, TranslationError) as exc:
        _update_job(
            job_id,
            status="error",
            error=str(exc),
        )
    except Exception as exc:
        _update_job(
            job_id,
            status="error",
            error=f"Altyazı ve çeviri oluşturulurken beklenmeyen bir hata oluştu: {exc}",
        )
    finally:
        _cleanup_job_files(request_temp_dir, video_path, wav_path)


@app.get("/api/health")
def health_check() -> dict[str, str]:
    """Sunucunun ayakta olduğunu doğrulayan temel sağlık uç noktası."""
    return {
        "status": "ok",
        "message": "Bağlantı hazır",
    }


@app.post("/api/transcribe")
def create_transcription(
    video: UploadFile = File(...),
    source_lang: str = Form("en"),
    target_lang: str = Form("tr"),
    model_size: str = Form(DEFAULT_MODEL_SIZE),
) -> dict[str, str]:
    """Videoyu geçici dosyaya kaydeder, arka plan görevini başlatır ve job_id döndürür."""
    normalized_source = (source_lang or "").strip().lower()
    normalized_target = (target_lang or "").strip().lower()
    normalized_model_size = normalize_model_size(model_size)

    if normalized_source not in SUPPORTED_LANGUAGES:
        raise HTTPException(
            status_code=400,
            detail=f"Desteklenmeyen kaynak dil kodu: {source_lang}",
        )

    if normalized_target not in SUPPORTED_LANGUAGES:
        raise HTTPException(
            status_code=400,
            detail=f"Desteklenmeyen hedef dil kodu: {target_lang}",
        )

    if normalized_source == normalized_target:
        raise HTTPException(
            status_code=400,
            detail="Kaynak ve hedef dil aynı olamaz. Çift altyazı için farklı diller seçin.",
        )

    if not video.filename:
        raise HTTPException(
            status_code=400,
            detail="Geçerli bir video dosyası seçilmedi.",
        )

    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    request_temp_dir = Path(tempfile.mkdtemp(prefix="job_", dir=str(TEMP_DIR)))

    raw_suffix = Path(video.filename).suffix.lower()
    suffix = raw_suffix if raw_suffix and len(raw_suffix) <= 10 else ".mp4"
    video_path = request_temp_dir / f"input{suffix}"
    wav_path = request_temp_dir / "audio.wav"

    try:
        with video_path.open("wb") as buffer:
            shutil.copyfileobj(video.file, buffer)

        if video_path.stat().st_size == 0:
            raise HTTPException(
                status_code=400,
                detail="Yüklenen video dosyası boş.",
            )
    except HTTPException:
        _cleanup_job_files(request_temp_dir, video_path, wav_path)
        raise
    except Exception as exc:
        _cleanup_job_files(request_temp_dir, video_path, wav_path)
        raise HTTPException(
            status_code=500,
            detail=f"Video dosyası kaydedilirken hata oluştu: {exc}",
        ) from exc
    finally:
        try:
            video.file.close()
        except Exception:
            pass

    job_id = str(uuid.uuid4())
    with jobs_lock:
        jobs[job_id] = {
            "status": "processing",
            "progress": 10,
            "step": "Video süresi kontrol ediliyor...",
            "segments": [],
            "error": None,
        }

    worker = threading.Thread(
        target=_run_transcription_job,
        args=(
            job_id,
            request_temp_dir,
            video_path,
            wav_path,
            normalized_source,
            normalized_target,
            normalized_model_size,
        ),
        name=f"transcribe-{job_id[:8]}",
        daemon=True,
    )
    worker.start()

    return {"job_id": job_id}


@app.get("/api/status/{job_id}")
def get_job_status(job_id: str) -> dict[str, Any]:
    """Arka planda çalışan altyazı/çeviri işinin güncel durumunu döndürür."""
    with jobs_lock:
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(
                status_code=404,
                detail="Belirtilen işlem kaydı bulunamadı.",
            )
        return {
            "status": job["status"],
            "progress": job["progress"],
            "step": job["step"],
            "segments": job["segments"],
            "error": job["error"],
        }


@app.post("/api/translate-word")
def create_word_translation(payload: WordTranslationRequest) -> dict[str, str]:
    """Tekil kelimenin noktalama işaretlerini temizleyip hedef dile çevirir."""
    normalized_source = (payload.source_lang or "").strip().lower()
    normalized_target = (payload.target_lang or "").strip().lower()

    if normalized_source not in SUPPORTED_LANGUAGES:
        raise HTTPException(
            status_code=400,
            detail=f"Desteklenmeyen kaynak dil kodu: {payload.source_lang}",
        )

    if normalized_target not in SUPPORTED_LANGUAGES:
        raise HTTPException(
            status_code=400,
            detail=f"Desteklenmeyen hedef dil kodu: {payload.target_lang}",
        )

    if normalized_source == normalized_target:
        raise HTTPException(
            status_code=400,
            detail="Kaynak ve hedef dil aynı olamaz. Çeviri için farklı diller seçin.",
        )

    cleaned = clean_word(payload.word)
    if not cleaned:
        raise HTTPException(
            status_code=400,
            detail="Çevrilecek geçerli bir kelime bulunamadı.",
        )

    try:
        word, translation = translate_word(
            cleaned,
            source_lang=normalized_source,
            target_lang=normalized_target,
        )
        return {
            "word": word,
            "translation": translation,
        }
    except TranslationError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Kelime çevrilirken beklenmeyen bir hata oluştu: {exc}",
        ) from exc


app.mount(
    "/",
    StaticFiles(directory=str(FRONTEND_DIR), html=True),
    name="frontend",
)
