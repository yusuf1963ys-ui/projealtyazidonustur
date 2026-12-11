"""FFmpeg ve ffprobe kullanarak video süresi ölçme ve 16kHz mono WAV ses ayrıştırma modülü."""

from pathlib import Path
import shutil
import subprocess


class AudioExtractionError(RuntimeError):
    """Ses ayrıştırma veya video süresi okuma sırasında oluşan hataları temsil eder."""


def _find_binary(binary_name: str) -> str | None:
    """İstenen FFmpeg aracını PATH içinde veya ffmpeg dizininde arar."""
    found = shutil.which(binary_name)
    if found:
        return found

    if binary_name == "ffprobe":
        ffmpeg_bin = shutil.which("ffmpeg")
        if ffmpeg_bin:
            ffmpeg_path = Path(ffmpeg_bin)
            sibling = ffmpeg_path.with_name(
                "ffprobe.exe" if ffmpeg_path.suffix.lower() == ".exe" else "ffprobe"
            )
            if sibling.exists():
                return str(sibling)

    return None


def _run_ffprobe_duration(ffprobe_bin: str, source_path: Path, entry: str) -> float | None:
    command = [
        ffprobe_bin,
        "-v",
        "error",
        "-show_entries",
        entry,
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(source_path),
    ]
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            creationflags=creation_flags,
        )
    except FileNotFoundError as exc:
        raise AudioExtractionError(
            "ffprobe çalıştırılamadı. Lütfen FFmpeg'i kurup sistem PATH değişkenine ekleyin."
        ) from exc
    except OSError as exc:
        raise AudioExtractionError(
            f"ffprobe başlatılırken sistem hatası oluştu: {exc}"
        ) from exc

    if result.returncode != 0:
        return None

    for line in (result.stdout or "").splitlines():
        raw = line.strip()
        if not raw or raw.upper() == "N/A":
            continue
        try:
            duration = float(raw)
            if duration > 0:
                return duration
        except ValueError:
            continue

    return None


def get_video_duration(video_path: str | Path) -> float:
    """ffprobe kullanarak verilen video dosyasının süresini saniye cinsinden döndürür."""
    ffprobe_bin = _find_binary("ffprobe")
    if not ffprobe_bin:
        raise AudioExtractionError(
            "ffprobe (FFmpeg) bulunamadı. Lütfen FFmpeg'i kurup sistem PATH değişkenine ekleyin."
        )

    source_path = Path(video_path)
    if not source_path.exists():
        raise AudioExtractionError("Süresi ölçülecek video dosyası bulunamadı.")

    duration = _run_ffprobe_duration(ffprobe_bin, source_path, "format=duration")
    if duration is None:
        duration = _run_ffprobe_duration(ffprobe_bin, source_path, "stream=duration")

    if duration is None:
        raise AudioExtractionError(
            "Video süresi okunamadı. Dosyanın geçerli ve bozulmamış bir video olduğundan emin olun."
        )

    return duration


MUSIC_MODE_FILTER = "highpass=f=200,lowpass=f=3500,dynaudnorm"


def extract_audio(
    video_path: str | Path,
    output_wav_path: str | Path,
    music_mode: bool = False,
) -> Path:
    """Verilen video dosyasından 16kHz mono PCM WAV ses dosyası üretir."""
    ffmpeg_bin = _find_binary("ffmpeg")
    if not ffmpeg_bin:
        raise AudioExtractionError(
            "FFmpeg bulunamadı. Lütfen FFmpeg'i kurup sistem PATH değişkenine ekleyin."
        )

    source_path = Path(video_path)
    target_path = Path(output_wav_path)

    if not source_path.exists():
        raise AudioExtractionError("Ses ayrıştırılacak video dosyası bulunamadı.")

    target_path.parent.mkdir(parents=True, exist_ok=True)

    command = [
        ffmpeg_bin,
        "-y",
        "-i",
        str(source_path),
        "-vn",
    ]
    if music_mode:
        command.extend(["-af", MUSIC_MODE_FILTER])

    command.extend(
        [
            "-acodec",
            "pcm_s16le",
            "-ar",
            "16000",
            "-ac",
            "1",
            str(target_path),
        ]
    )

    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            creationflags=creation_flags,
        )
    except FileNotFoundError as exc:
        raise AudioExtractionError(
            "FFmpeg çalıştırılamadı. Kurulumu ve PATH ayarlarını kontrol edin."
        ) from exc
    except OSError as exc:
        raise AudioExtractionError(
            f"FFmpeg başlatılırken sistem hatası oluştu: {exc}"
        ) from exc

    if result.returncode != 0:
        stderr_lines = [
            line.strip()
            for line in (result.stderr or "").splitlines()
            if line.strip()
        ]
        stderr_lower = (result.stderr or "").lower()
        if "does not contain any stream" in stderr_lower or "no audio" in stderr_lower:
            raise AudioExtractionError(
                "Seçilen video dosyasında ses kanalı bulunamadı."
            )
        detail = stderr_lines[-1] if stderr_lines else "Bilinmeyen FFmpeg hatası."
        raise AudioExtractionError(
            f"FFmpeg videodan ses ayırırken hata oluştu: {detail}"
        )

    if not target_path.exists() or target_path.stat().st_size == 0:
        raise AudioExtractionError(
            "Ses dosyası oluşturulamadı veya video geçerli bir ses kanalı içermiyor."
        )

    return target_path
