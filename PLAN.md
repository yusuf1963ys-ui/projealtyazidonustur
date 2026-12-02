# Proje Yol Haritası

Bilgisayardaki en fazla 30 dakikalık videoları cümle cümle çift yönlü çeviren ve çift altyazı ile oynatan yerel PC dil öğrenme uygulamasının 6 fazlı geliştirme planı:

## Faz 1: İskelet ve PC Penceresi (Tamamlandı)
- [x] Temel klasör yapısının (`backend/`, `frontend/`, `app.py`) kurulması.
- [x] `FastAPI` + `uvicorn` ile yerel sunucu ve `/api/health` uç noktasının oluşturulması.
- [x] `pywebview` ile yerel masaüstü penceresinin açılması ve başlangıç ekranında bağlantı durumunun doğrulanması.

## Faz 2: Yerel Video Seçimi ve Oynatıcı (Tamamlandı)
- [x] Bilgisayardan yerel video dosyası seçme akışı ve `URL.createObjectURL` ile anında oynatma.
- [x] HTML5 `<video controls>` oynatıcısı ve koyu temalı masaüstü yerleşimi.
- [x] Kaynak/Hedef dil seçicileri, çift yönlü dil değiştirme (`⇄`) butonu ve aynı dil uyarısı.

## Faz 3: FFmpeg + faster-whisper Altyazı (Tamamlandı)
- [x] `backend/audio.py` içinde FFmpeg ile videodan 16kHz mono WAV ses ayrıştırma.
- [x] `backend/transcribe.py` içinde `faster-whisper` (`base`, CPU `int8` / CUDA) ile zaman damgalı altyazı üretimi.
- [x] Geçici video ve WAV dosyalarının işlem sonunda diskten otomatik temizlenmesi ve oynatıcıyla senkronize altyazı gösterimi.

## Faz 4: Argos Translate Çift Altyazı (Tamamlandı)
- [x] `backend/translate.py` içinde Argos Translate ile otomatik dil paketi kurulumu ve çevrimdışı cümle çevirisi.
- [x] Doğrudan paketi olmayan dil çiftlerinde İngilizce (`en`) üzerinden otomatik ara çeviri (pivot) ve düşük bellekli sıralı `int8` çalışma.
- [x] Orijinal ve çevrilmiş metnin video altında çift altyazı olarak senkronize gösterilmesi.

## Faz 5: Cümle Tekrarı ve Kelime Baloncuğu (Tamamlandı)
- [x] Aktif cümleyi tek tıkla (**Cümleyi Tekrarla**) veya **`R`** kısayoluyla baştan sona oynatıp bitişte duraklatma.
- [x] `POST /api/translate-word` uç noktası ile noktalama temizleme ve tekil kelime çevirisi.
- [x] Orijinal altyazıdaki tıklanabilir kelimeler ve video otomatik duraklatmalı kelime anlam baloncuğu.

## Faz 6: 30 dk Desteği, Arka Plan İşleme ve Son Dokunuşlar (Tamamlandı)
- [x] `ffprobe` ile arka uçta video süresi ölçümü (`get_video_duration`) ve 30 dakika (1800 sn) süre sınırı denetimi.
- [x] `POST /api/transcribe` (anında `job_id` dönüşlü arka plan iş parçacığı) ve `GET /api/status/{job_id}` durum takibi.
- [x] Tarayıcıda 30 dakika ön kontrolü, canlı ilerleme çubuğu (progress bar) ve 1 saniyelik durum sorgulama (polling).
- [x] Güncel kurulum/çalıştırma rehberi (`README.md`) ve proje yol haritasının (`PLAN.md`) tamamlanması.
