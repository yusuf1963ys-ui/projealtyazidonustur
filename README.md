# Çift Altyazı - Yerel PC Dil Öğrenme Uygulaması

Bilgisayarınızdaki en fazla **30 dakikalık** videoları yerel olarak yazıya döken, cümle cümle çift yönlü çeviren ve etkileşimli çift altyazı ile oynatan masaüstü dil öğrenme uygulamasıdır.

## Özellikler
- **Yerel Masaüstü Uygulaması:** `pywebview` + `FastAPI` (`uvicorn`) ile tamamen bilgisayarınızda çalışır.
- **Anında Yerel Video Oynatma:** Seçilen video doğrudan HTML5 oynatıcıya yüklenir; 30 dakika (1800 saniye) süre sınırı hem arayüzde hem arka uçta (`ffprobe`) kontrol edilir.
- **Otomatik Altyazı Çıkarma:** FFmpeg ile 16kHz mono ses ayrıştırma ve `faster-whisper` (`base`, düşük bellekli CPU `int8` / CUDA desteği) ile zaman damgalı altyazı üretimi.
- **Çevrimdışı Çift Yönlü Çeviri:** `Argos Translate` ile Türkçe, İngilizce, Almanca, Fransızca ve İspanyolca arasında çift yönlü çeviri (doğrudan paket yoksa otomatik İngilizce ara çeviri / pivot). Dil paketleri ilk kullanımda otomatik indirilir, sonrasında çevrimdışı çalışır.
- **Arka Plan İşleme ve İlerleme Çubuğu:** Uzun (30 dakikaya kadar) videolarda HTTP zaman aşımını ve arayüz donmasını önlemek için arka plan görevi (`job_id`) ve adım adım ilerleme takibi (`/api/status/{job_id}`).
- **Dil Öğrenme Araçları:**
  - **Cümleyi Tekrarla (`R`):** Aktif cümleyi tek tıkla veya `R` kısayoluyla baştan sona dinleyip bitişte otomatik duraklatma.
  - **Kelime Anlam Baloncuğu:** Orijinal altyazıdaki herhangi bir kelimeye tıklayınca videoyu duraklatıp kelimenin hedef dildeki karşılığını anında gösterme.

## Gereksinimler
- **Python 3.12** (önerilen ve test edilen sürüm)
- **FFmpeg** (ve birlikte gelen **`ffprobe`**) — sistem `PATH` değişkeninde tanımlı olmalıdır.
- **`av<18`** — `faster-whisper` ile Windows uyumluluğu için PyAV 18 öncesi sürüm gereklidir.
- İlk kullanımda Whisper `base` modeli ve seçilen Argos Translate dil paketlerinin indirilebilmesi için internet bağlantısı (indirildikten sonra çevrimdışı çalışır).

## Kurulum ve Çalıştırma (Windows PowerShell)

1. **FFmpeg ve ffprobe kurulumunu doğrulayın:**
   ```powershell
   ffmpeg -version
   ffprobe -version
   ```
   *(Yüklü değilse `winget install Gyan.FFmpeg` komutuyla kurup PowerShell penceresini yeniden açın.)*

2. **Proje klasöründe Python 3.12 ile sanal ortam (`venv`) oluşturun:**
   ```powershell
   py -3.12 -m venv venv
   ```
   *(Varsayılan `python` komutunuz 3.12 ise `python -m venv venv` de kullanabilirsiniz.)*

3. **Sanal ortamı etkinleştirin:**
   ```powershell
   .\venv\Scripts\Activate.ps1
   ```
   *(PowerShell betik çalıştırma kısıtlaması alırsanız önce `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` komutunu çalıştırıp bu adımı tekrarlayın.)*

4. **`av<18` ve proje bağımlılıklarını yükleyin:**
   ```powershell
   pip install "av<18"
   pip install -r requirements.txt
   ```

5. **Uygulamayı başlatın:**
   ```powershell
   python app.py
   ```

## Kullanım Özeti
1. **Video Seç** ile bilgisayarınızdan en fazla 30 dakikalık bir video seçin.
2. **Kaynak** ve **Hedef** dilleri seçin (dilerseniz **`⇄`** ile yönü tersine çevirin).
3. **Altyazı Oluştur** butonuna tıklayın ve ilerleme çubuğundan adımları canlı takip edin.
4. Video oynarken:
   - Aktif cümleyi tekrar dinlemek için **↻ Cümleyi Tekrarla** butonuna veya **`R`** tuşuna basın.
   - Bilmediğiniz bir kelimenin anlamını görmek için orijinal altyazıda o kelimeye tıklayın.

## Proje Yapısı
- `app.py`: Düşük bellek/iş parçacığı ayarlarını uygular, FastAPI sunucusunu arka plan iş parçacığında başlatır ve `pywebview` penceresini açar.
- `backend/server.py`: FastAPI uç noktaları (`/api/health`, `/api/transcribe`, `/api/status/{job_id}`, `/api/translate-word`) ve arka plan görev yönetimi.
- `backend/audio.py`: `ffprobe` ile video süresi ölçümü ve FFmpeg ile 16kHz mono WAV ses ayrıştırma.
- `backend/transcribe.py`: `faster-whisper` ile zaman damgalı altyazı üretimi ve bellek boşaltma.
- `backend/translate.py`: Argos Translate paket yönetimi, düşük bellekli `int8` sıralı (doğrudan/pivot) cümle ve kelime çevirisi.
- `frontend/`: Sade HTML, CSS ve JavaScript arayüzü (`index.html`, `style.css`, `app.js`).
- `PLAN.md`: Tamamlanan 6 fazlı proje yol haritası.
