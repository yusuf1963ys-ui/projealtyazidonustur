"""FastAPI yerel sunucu, statik arayüz sunumu, arka plan altyazı/çeviri görevleri."""

from pathlib import Path
import shutil
import tempfile
import threading
from typing import Any
import uuid

from fastapi import FastAPI, File, Form, HTTPException, Response, UploadFile
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend.audio import AudioExtractionError, extract_audio, get_video_duration
from backend.transcribe import (
    DEFAULT_MODEL_SIZE,
    TranscriptionCancelledError,
    TranscriptionError,
    normalize_model_size,
    transcribe_audio,
    unload_model,
)
from backend.translate import (
    TranslationCancelledError,
    TranslationError,
    clean_word,
    translate_texts,
    translate_word,
)
from backend.vocab import (
    add_vocab_item,
    delete_vocab_item,
    export_vocab_csv_bytes,
    load_vocab,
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
    version="1.4.0",
)


class WordTranslationRequest(BaseModel):
    word: str
    source_lang: str
    target_lang: str


class VocabCreateRequest(BaseModel):
    word: str
    translation: str
    source_lang: str
    target_lang: str
    context: str = ""


def _is_job_cancelled(job_id: str) -> bool:
    with jobs_lock:
        job = jobs.get(job_id)
        return bool(job and job.get("cancelled"))


def _update_job(job_id: str, **updates: Any) -> None:
    with jobs_lock:
        job = jobs.get(job_id)
        if job is None:
            return
        if job.get("cancelled") and not updates.get("cancelled"):
            return
        job.update(updates)


def _mark_job_cancelled(job_id: str) -> None:
    with jobs_lock:
        job = jobs.get(job_id)
        if job is not None:
            job["cancelled"] = True
            job["status"] = "cancelled"
            job["step"] = "İşlem iptal edildi."
            job["error"] = None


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
    music_mode: bool,
) -> None:
    """Video işleme hattını arka plan iş parçacığında adım adım yürütür."""
    cancel_check = lambda: _is_job_cancelled(job_id)

    try:
        if cancel_check():
            _mark_job_cancelled(job_id)
            return

        _update_job(
            job_id,
            status="processing",
            progress=10,
            step="Video süresi kontrol ediliyor...",
        )
        duration = get_video_duration(video_path)
        if cancel_check():
            _mark_job_cancelled(job_id)
            return

        if duration > MAX_VIDEO_DURATION_SECONDS:
            _update_job(
                job_id,
                status="error",
                progress=10,
                step="Video süre sınırını aşıyor.",
                error="Video 30 dakikadan uzun olamaz.",
            )
            return

        ffmpeg_step = (
            "Videodan ses ayrıştırılıyor (FFmpeg · Müzik Modu)..."
            if music_mode
            else "Videodan ses ayrıştırılıyor (FFmpeg)..."
        )
        _update_job(
            job_id,
            status="processing",
            progress=25,
            step=ffmpeg_step,
        )
        extract_audio(video_path, wav_path, music_mode=music_mode)
        if cancel_check():
            _mark_job_cancelled(job_id)
            return

        whisper_step = (
            f"Şarkı sözleri metne dönüştürülüyor (faster-whisper · {model_size} · Müzik Modu)..."
            if music_mode
            else f"Konuşmalar metne dönüştürülüyor (faster-whisper · {model_size})..."
        )
        _update_job(
            job_id,
            status="processing",
            progress=55,
            step=whisper_step,
        )
        segments, transcribe_notice = transcribe_audio(
            wav_path,
            source_lang=source_lang,
            model_size=model_size,
            music_mode=music_mode,
            cancel_check=cancel_check,
        )
        if transcribe_notice:
            _update_job(job_id, notice=transcribe_notice)

        if cancel_check():
            _mark_job_cancelled(job_id)
            return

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
                    cancel_check=cancel_check,
                )
            except TranslationError as exc:
                if cancel_check():
                    _mark_job_cancelled(job_id)
                    return
                # Düşük RAM'li sistemlerde bellek yetmezse Whisper önbelleğini boşaltıp tekrar dene
                if "memory" in str(exc).lower() or "alloc" in str(exc).lower():
                    unload_model()
                    translations = translate_texts(
                        source_texts,
                        source_lang=source_lang,
                        target_lang=target_lang,
                        cancel_check=cancel_check,
                    )
                else:
                    raise

            if cancel_check():
                _mark_job_cancelled(job_id)
                return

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

        if cancel_check():
            _mark_job_cancelled(job_id)
            return

        _update_job(
            job_id,
            status="done",
            progress=100,
            step="Çift altyazı hazır.",
            segments=translated_segments,
            error=None,
        )
    except (TranscriptionCancelledError, TranslationCancelledError):
        _mark_job_cancelled(job_id)
    except (AudioExtractionError, TranscriptionError, TranslationError) as exc:
        if cancel_check():
            _mark_job_cancelled(job_id)
        else:
            _update_job(
                job_id,
                status="error",
                error=str(exc),
            )
    except Exception as exc:
        if cancel_check():
            _mark_job_cancelled(job_id)
        else:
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
    music_mode: bool = Form(False),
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
            "notice": None,
            "cancelled": False,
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
            bool(music_mode),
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
            "notice": job["notice"],
            "cancelled": job["cancelled"],
        }


@app.post("/api/cancel/{job_id}")
def cancel_job(job_id: str) -> dict[str, Any]:
    """Arka planda çalışan ilgili altyazı/çeviri işini iptal eder."""
    with jobs_lock:
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(
                status_code=404,
                detail="Belirtilen işlem kaydı bulunamadı.",
            )
        if job["status"] == "processing":
            job["cancelled"] = True
            job["status"] = "cancelled"
            job["step"] = "İşlem iptal edildi."
            job["error"] = None
        return {
            "job_id": job_id,
            "status": job["status"],
            "cancelled": job["cancelled"],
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


@app.get("/api/vocab")
def list_vocab() -> list[dict[str, str]]:
    """Kelime defterindeki tüm kayıtları liste olarak döndürür."""
    return load_vocab()


@app.post("/api/vocab")
def create_vocab_item(payload: VocabCreateRequest) -> dict[str, Any]:
    """Kelime defterine yeni bir kayıt ekler (aynı kelime + dil çiftini tekrarlamaz)."""
    cleaned_word = clean_word(payload.word) or (payload.word or "").strip()
    cleaned_translation = (payload.translation or "").strip()
    normalized_source = (payload.source_lang or "").strip().lower()
    normalized_target = (payload.target_lang or "").strip().lower()

    if not cleaned_word or not cleaned_translation:
        raise HTTPException(
            status_code=400,
            detail="Kelime ve çeviri alanları boş olamaz.",
        )

    if normalized_source not in SUPPORTED_LANGUAGES or normalized_target not in SUPPORTED_LANGUAGES:
        raise HTTPException(
            status_code=400,
            detail="Geçersiz kaynak veya hedef dil kodu.",
        )

    item, added, items = add_vocab_item(
        word=cleaned_word,
        translation=cleaned_translation,
        source_lang=normalized_source,
        target_lang=normalized_target,
        context=payload.context,
    )
    return {
        "item": item,
        "added": added,
        "items": items,
    }


@app.get("/api/vocab/export")
def export_vocab_csv() -> Response:
    """Kelime defterini UTF-8 BOM (utf-8-sig) CSV dosyası olarak indirilebilir döndürür."""
    csv_bytes = export_vocab_csv_bytes()
    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="kelime_defterim.csv"',
            "Cache-Control": "no-store",
        },
    )


@app.delete("/api/vocab/{item_id}")
def remove_vocab_item(item_id: str) -> dict[str, Any]:
    """Verilen kimliğe sahip kelime kaydını defterden siler."""
    deleted, items = delete_vocab_item(item_id)
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail="Silinecek kelime kaydı bulunamadı.",
        )
    return {
        "deleted": True,
        "id": item_id,
        "items": items,
    }


app.mount(
    "/",
    StaticFiles(directory=str(FRONTEND_DIR), html=True),
    name="frontend",
)
