"""deep-translator (birincil) ve tembel yüklemeli Argos Translate (çevrimdışı yedek) çeviri modülü."""

import gc
import os
import re
import threading
from typing import Callable

PIVOT_LANG = "en"
TRANSLATE_BATCH_SIZE = 8
TRANSLATE_BEAM_SIZE = 2
TRANSLATE_INTRA_THREADS = 2

_package_lock = threading.Lock()


class TranslationError(RuntimeError):
    """Çeviri veya dil paketi kurulumu sırasında oluşan hataları temsil eder."""


class TranslationCancelledError(RuntimeError):
    """Çeviri işlemi kullanıcı tarafından iptal edildiğinde fırlatılır."""


def _normalize_lang(lang_code: str) -> str:
    return (lang_code or "").strip().lower()


def _import_argos_dependencies():
    """argostranslate ve ctranslate2 kütüphanelerini yalnızca yedek gerektiğinde yükler."""
    os.environ.setdefault("MKL_NUM_THREADS", "2")
    os.environ.setdefault("OMP_NUM_THREADS", "2")
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "2")
    os.environ.setdefault("ARGOS_COMPUTE_TYPE", "int8")
    os.environ.setdefault("ARGOS_INTRA_THREADS", "2")
    os.environ.setdefault("ARGOS_INTER_THREADS", "1")
    os.environ.setdefault("ARGOS_BATCH_SIZE", "8")
    os.environ.setdefault("ARGOS_BEAM_SIZE", "2")

    try:
        import argostranslate.package as argos_package
        import ctranslate2
    except ImportError as exc:
        raise TranslationError(
            "Çevrimdışı yedek motoru (argostranslate) yüklü değil. "
            "Lütfen 'pip install -r requirements.txt' komutunu çalıştırın."
        ) from exc

    return argos_package, ctranslate2


def _find_installed_package(argos_package, from_code: str, to_code: str):
    installed = argos_package.get_installed_packages()
    return next(
        (
            pkg
            for pkg in installed
            if getattr(pkg, "type", "translate") == "translate"
            and pkg.from_code == from_code
            and pkg.to_code == to_code
        ),
        None,
    )


def _install_pair(
    argos_package,
    available_packages: list,
    from_code: str,
    to_code: str,
) -> None:
    """Belirtilen dil çifti için Argos paketini indirip kurar."""
    if _find_installed_package(argos_package, from_code, to_code) is not None:
        return

    match = next(
        (
            pkg
            for pkg in available_packages
            if getattr(pkg, "type", "translate") == "translate"
            and pkg.from_code == from_code
            and pkg.to_code == to_code
        ),
        None,
    )
    if match is None:
        raise TranslationError(
            f"'{from_code} -> {to_code}' dil çifti için Argos Translate paketi bulunamadı."
        )

    try:
        download_path = match.download()
        argos_package.install_from_path(download_path)
    except Exception as exc:
        raise TranslationError(
            f"'{from_code} -> {to_code}' dil paketi indirilemedi veya kurulamadı. "
            f"İnternet bağlantınızı kontrol edip tekrar deneyin. (Detay: {exc})"
        ) from exc


def _ensure_argos_packages(argos_package, source_lang: str, target_lang: str) -> list:
    """Gerekli doğrudan veya İngilizce pivotlu Argos paketlerini bulur/kurar."""
    source = _normalize_lang(source_lang)
    target = _normalize_lang(target_lang)

    if not source or not target:
        raise TranslationError("Kaynak ve hedef dil kodları boş olamaz.")

    if source == target:
        return []

    with _package_lock:
        direct_pkg = _find_installed_package(argos_package, source, target)
        if direct_pkg is not None:
            return [direct_pkg]

        if source != PIVOT_LANG and target != PIVOT_LANG:
            first_pkg = _find_installed_package(argos_package, source, PIVOT_LANG)
            second_pkg = _find_installed_package(argos_package, PIVOT_LANG, target)
            if first_pkg is not None and second_pkg is not None:
                return [first_pkg, second_pkg]

        try:
            argos_package.update_package_index()
            available_packages = argos_package.get_available_packages()
        except Exception as exc:
            raise TranslationError(
                "İnternet çevirisi başarısız oldu ve çevrimdışı Argos dil paketi "
                f"henüz kurulu değil. (Detay: {exc})"
            ) from exc

        direct_available = next(
            (
                pkg
                for pkg in available_packages
                if getattr(pkg, "type", "translate") == "translate"
                and pkg.from_code == source
                and pkg.to_code == target
            ),
            None,
        )

        if direct_available is not None:
            _install_pair(argos_package, available_packages, source, target)
            installed_pkg = _find_installed_package(argos_package, source, target)
            if installed_pkg is None:
                raise TranslationError(
                    f"'{source} -> {target}' dil paketi kuruldu ancak yüklenemedi."
                )
            return [installed_pkg]

        if source != PIVOT_LANG and target != PIVOT_LANG:
            _install_pair(argos_package, available_packages, source, PIVOT_LANG)
            _install_pair(argos_package, available_packages, PIVOT_LANG, target)
            first_pkg = _find_installed_package(argos_package, source, PIVOT_LANG)
            second_pkg = _find_installed_package(argos_package, PIVOT_LANG, target)
            if first_pkg is None or second_pkg is None:
                raise TranslationError(
                    f"'{source} -> {target}' ara çeviri paketleri kuruldu ancak yüklenemedi."
                )
            return [first_pkg, second_pkg]

        raise TranslationError(
            f"'{source} -> {target}' dil çifti için uygun Argos Translate paketi bulunamadı."
        )


def _translate_with_argos_package(
    ctranslate2_mod,
    pkg,
    texts: list[str],
    cancel_check: Callable[[], bool] | None = None,
) -> list[str]:
    """Tek bir Argos paketini düşük bellekli int8 CTranslate2 ile çalıştırıp bellekten boşaltır."""
    if cancel_check and cancel_check():
        raise TranslationCancelledError("İşlem kullanıcı tarafından iptal edildi.")

    model_path = str(pkg.package_path / "model")
    translator = ctranslate2_mod.Translator(
        model_path,
        device="cpu",
        compute_type="int8",
        inter_threads=1,
        intra_threads=TRANSLATE_INTRA_THREADS,
    )

    try:
        results = [""] * len(texts)
        non_empty_indices: list[int] = []
        tokenized_inputs: list[list[str]] = []

        for idx, text in enumerate(texts):
            if cancel_check and cancel_check():
                raise TranslationCancelledError("İşlem kullanıcı tarafından iptal edildi.")
            cleaned = (text or "").strip()
            if not cleaned:
                continue
            tokens = pkg.tokenizer.encode(cleaned)
            if not tokens:
                continue
            non_empty_indices.append(idx)
            tokenized_inputs.append(tokens)

        target_prefix_token = getattr(pkg, "target_prefix", "") or ""

        for start in range(0, len(tokenized_inputs), TRANSLATE_BATCH_SIZE):
            if cancel_check and cancel_check():
                raise TranslationCancelledError("İşlem kullanıcı tarafından iptal edildi.")

            batch_tokens = tokenized_inputs[start : start + TRANSLATE_BATCH_SIZE]
            batch_indices = non_empty_indices[start : start + TRANSLATE_BATCH_SIZE]
            target_prefix = (
                [[target_prefix_token]] * len(batch_tokens)
                if target_prefix_token
                else None
            )

            translated_batch = translator.translate_batch(
                batch_tokens,
                target_prefix=target_prefix,
                replace_unknowns=True,
                max_batch_size=TRANSLATE_BATCH_SIZE,
                batch_type="examples",
                beam_size=TRANSLATE_BEAM_SIZE,
                num_hypotheses=1,
                length_penalty=0.2,
            )

            for out_idx, item in zip(batch_indices, translated_batch):
                out_tokens = item.hypotheses[0] if item.hypotheses else []
                decoded = pkg.tokenizer.decode(out_tokens)
                if target_prefix_token and decoded.startswith(target_prefix_token):
                    decoded = decoded[len(target_prefix_token) :]
                results[out_idx] = decoded.strip()

        return results
    finally:
        try:
            translator.unload_model()
        except Exception:
            pass
        del translator
        gc.collect()


def _translate_texts_argos(
    texts: list[str],
    source_lang: str,
    target_lang: str,
    cancel_check: Callable[[], bool] | None = None,
) -> list[str]:
    """Çevrimdışı yedek olarak Argos Translate'i tembel yükleyerek çeviri yapar."""
    if not texts:
        return []

    if cancel_check and cancel_check():
        raise TranslationCancelledError("İşlem kullanıcı tarafından iptal edildi.")

    argos_package, ctranslate2_mod = _import_argos_dependencies()
    packages = _ensure_argos_packages(argos_package, source_lang, target_lang)
    if not packages:
        return [(text or "").strip() for text in texts]

    current_texts = list(texts)
    try:
        for pkg in packages:
            if cancel_check and cancel_check():
                raise TranslationCancelledError("İşlem kullanıcı tarafından iptal edildi.")
            current_texts = _translate_with_argos_package(
                ctranslate2_mod,
                pkg,
                current_texts,
                cancel_check=cancel_check,
            )
        return current_texts
    except (TranslationError, TranslationCancelledError):
        raise
    except Exception as exc:
        raise TranslationError(
            f"Çevrimdışı yedek çeviride hata oluştu: {exc}"
        ) from exc


def translate_texts(
    texts: list[str],
    source_lang: str,
    target_lang: str,
    cancel_check: Callable[[], bool] | None = None,
) -> list[str]:
    """Önce deep-translator (GoogleTranslator), ağ hatasında tembel Argos Translate ile çevirir."""
    if not texts:
        return []

    source = _normalize_lang(source_lang)
    target = _normalize_lang(target_lang)
    if not source or not target:
        raise TranslationError("Kaynak ve hedef dil kodları boş olamaz.")

    if source == target:
        return [(text or "").strip() for text in texts]

    if cancel_check and cancel_check():
        raise TranslationCancelledError("İşlem kullanıcı tarafından iptal edildi.")

    results: list[str] = []
    failed_index: int | None = None

    try:
        from deep_translator import GoogleTranslator

        translator = GoogleTranslator(source=source, target=target)
        for idx, text in enumerate(texts):
            if cancel_check and cancel_check():
                raise TranslationCancelledError("İşlem kullanıcı tarafından iptal edildi.")

            cleaned = (text or "").strip()
            if not cleaned:
                results.append("")
                continue

            translated = translator.translate(cleaned)
            results.append((translated or "").strip())

        return results
    except TranslationCancelledError:
        raise
    except Exception:
        failed_index = len(results)

    # Ağ/bağlantı hatasında kalan cümleler için argostranslate'i yalnızca burada içe aktar
    remaining_texts = texts[failed_index:]
    fallback_results = _translate_texts_argos(
        remaining_texts,
        source_lang=source,
        target_lang=target,
        cancel_check=cancel_check,
    )
    return results + fallback_results


def clean_word(word: str) -> str:
    """Kelimenin başındaki ve sonundaki noktalama işaretlerini temizler."""
    stripped = (word or "").strip()
    if not stripped:
        return ""
    cleaned = re.sub(r"^[^\w]+|[^\w]+$", "", stripped, flags=re.UNICODE)
    return cleaned.strip("_").strip()


def translate_text(text: str, source_lang: str, target_lang: str) -> str:
    """Tek bir metni source_lang dilinden target_lang diline çevirir."""
    cleaned = (text or "").strip()
    if not cleaned:
        return ""
    return translate_texts([cleaned], source_lang=source_lang, target_lang=target_lang)[0]


def translate_word(word: str, source_lang: str, target_lang: str) -> tuple[str, str]:
    """Tekil bir kelimeyi noktalama işaretlerinden arındırıp hedef dile çevirir."""
    cleaned = clean_word(word)
    if not cleaned:
        raise TranslationError("Çevrilecek geçerli bir kelime bulunamadı.")
    translated = translate_text(
        cleaned,
        source_lang=source_lang,
        target_lang=target_lang,
    )
    return cleaned, translated
