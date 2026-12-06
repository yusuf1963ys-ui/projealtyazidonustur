"""Yerel kelime defteri depolama (data/vocab.json) ve CSV dışa aktarma modülü."""

import csv
import io
import json
import os
from pathlib import Path
import threading
import uuid

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
VOCAB_FILE = DATA_DIR / "vocab.json"

CSV_HEADERS = ["Kelime", "Ceviri", "Kaynak Dil", "Hedef Dil", "Ornek Cumle"]

_vocab_lock = threading.Lock()


def _read_items_unlocked() -> list[dict[str, str]]:
    if not VOCAB_FILE.exists():
        return []

    try:
        raw = VOCAB_FILE.read_text(encoding="utf-8")
        if not raw.strip():
            return []
        data = json.loads(raw)
        if not isinstance(data, list):
            return []
    except (OSError, json.JSONDecodeError):
        return []

    items: list[dict[str, str]] = []
    for entry in data:
        if not isinstance(entry, dict):
            continue
        item_id = str(entry.get("id") or "").strip()
        word = str(entry.get("word") or "").strip()
        translation = str(entry.get("translation") or "").strip()
        source_lang = str(entry.get("source_lang") or "").strip().lower()
        target_lang = str(entry.get("target_lang") or "").strip().lower()
        context = str(entry.get("context") or "").strip()
        if not item_id or not word:
            continue
        items.append(
            {
                "id": item_id,
                "word": word,
                "translation": translation,
                "source_lang": source_lang,
                "target_lang": target_lang,
                "context": context,
            }
        )
    return items


def _write_items_unlocked(items: list[dict[str, str]]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp_path = VOCAB_FILE.with_suffix(".json.tmp")
    tmp_path.write_text(
        json.dumps(items, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(tmp_path, VOCAB_FILE)


def load_vocab() -> list[dict[str, str]]:
    """Kayıtlı tüm kelime defteri kayıtlarını döndürür."""
    with _vocab_lock:
        return _read_items_unlocked()


def _normalize_word_key(word: str, lang: str) -> str:
    cleaned = (word or "").strip()
    if (lang or "").strip().lower() == "tr":
        cleaned = cleaned.replace("I", "ı").replace("İ", "i")
    return cleaned.casefold()


def add_vocab_item(
    word: str,
    translation: str,
    source_lang: str,
    target_lang: str,
    context: str = "",
) -> tuple[dict[str, str], bool, list[dict[str, str]]]:
    """Yeni kelime kaydı ekler; aynı kelime + dil çifti zaten varsa tekrar eklemez."""
    clean_w = (word or "").strip()
    clean_t = (translation or "").strip()
    clean_src = (source_lang or "").strip().lower()
    clean_tgt = (target_lang or "").strip().lower()
    clean_ctx = (context or "").strip()

    with _vocab_lock:
        items = _read_items_unlocked()
        target_key = (_normalize_word_key(clean_w, clean_src), clean_src, clean_tgt)

        for existing in items:
            existing_src = existing["source_lang"].lower()
            existing_key = (
                _normalize_word_key(existing["word"], existing_src),
                existing_src,
                existing["target_lang"].lower(),
            )
            if existing_key == target_key:
                return existing, False, items

        new_item: dict[str, str] = {
            "id": str(uuid.uuid4()),
            "word": clean_w,
            "translation": clean_t,
            "source_lang": clean_src,
            "target_lang": clean_tgt,
            "context": clean_ctx,
        }
        items.insert(0, new_item)
        _write_items_unlocked(items)
        return new_item, True, items


def delete_vocab_item(item_id: str) -> tuple[bool, list[dict[str, str]]]:
    """Verilen kimliğe sahip kelime kaydını siler."""
    target_id = (item_id or "").strip()
    with _vocab_lock:
        items = _read_items_unlocked()
        updated = [item for item in items if item["id"] != target_id]
        if len(updated) == len(items):
            return False, items
        _write_items_unlocked(updated)
        return True, updated


def export_vocab_csv_bytes() -> bytes:
    """Kayıtlı kelimeleri Excel ve Anki uyumlu UTF-8 BOM (utf-8-sig) CSV olarak üretir."""
    items = load_vocab()
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(CSV_HEADERS)
    for item in items:
        writer.writerow(
            [
                item["word"],
                item["translation"],
                item["source_lang"],
                item["target_lang"],
                item["context"],
            ]
        )
    return buffer.getvalue().encode("utf-8-sig")
