# F9 — Codex inceleme 3: GO

**Güncel sonuç: GO. HIGH 1 CLOSED, HIGH 2 CLOSED; açık HIGH/CRITICAL yok.**

Zaman: `2026-10-17T23:07:03.535586+00:00`. Ön kayıttaki F9 hücresi ve tam `F9: GO` satırı dolduruldu. Kabul bloğunda yalnız F9
placeholderı yerine gerçek inceleme referansı yazıldı; veri, politika, tahminler ve kabul ölçütleri değiştirilmedi.
Bu GO, F9 incelemesinin kapanışıdır; eğitim/VM başlatma veya dağıtım işlemi yapılmadı.

## HIGH 2 nasıl kapandı

- `scripts/gate7_freeze.py`, ön kayıttaki politika SHA-256'sını ve sabit commit'in gate/replay kodunu doğruluyor.
  Eksik/tekrarlı metadata, bilinmeyen commit, değişmiş veya yeni gate modülü ve farklı thresholds belgesi hata.
- Başlatıcı, herhangi bir Colab çağrısından önce W4 manifestindeki **13 dosyanın** tam MD5'lerini kontrol ediyor.
  Kontrol VM isteğinden hemen önce tekrarlanıyor; paketleme/bakiye sorgusu sırasında oluşan değişiklik de durduruyor.
- Manifest üç probe, altı pencere, üç incumbent tahmini ve politikayı içeriyor; beklenen değerler önceki commit'li
  ön kayıttan alındı. Güncel dosyalar esas alınarak yeni beklenen hash üretilmedi. Eksik dosya veya alan atlanamıyor.
- `g4_ortak.py`, gate modülleri import edilmeden ve politika yüklenmeden önce denetliyor. `freeze_check`,
  uyumsuzlukta artık SystemExit/FROZEN_STATE_ERROR ile bitiyor; karar/rapor üretilemiyor. CLI SHA override ön kaydı aşamıyor.
- `report_fresh_v4.py --frozen-prereg eval/validation_gate7.md`, politika ve kodu girdi/tahminleri okumadan kontrol
  ediyor. Genel `--expect-policy-sha` da farklı hash'te exit 2 veriyor; hesap veya rapor üretmiyor.
- Laya dosyaları bu repo dışında olduğundan, uygulanan altı dosya değişikliği `eval/gate7_laya_high2.patch` içinde
  saklandı. `git apply --unidiff-zero` ile temiz geçici kopyaya uygulanıp altı dosyada birebir sonuç verdiği doğrulandı. Güncel SHA-256'lar JSON kaydında.

## Doğrulama

- **27/27** başlatıcı kontrolü geçti. Politika/kod farklıyken gerçek veya taklit VM isteğine gidilmedi;
  ilk kontrolden sonra taklit usage sırasında kod değişmesi de ikinci kontrolde durdu. Gerçek Colab çağrısı yok.
- **65 pytest** geçti: ortak freeze kontrolü, istatistik ve rapor testleri. Her probe/pencere/tahmin dosyasının
  tek başına bozulması, eksik dosya/manifest, kod/politika farkı, override ve rapor öncesi ret sınandı.
- W4'ün **13 gerçek dosyası** kayıtlı hash'lerle eşleşiyor. Tahminler yalnız checksum için opak bayt olarak okundu;
  JSON içerikleri ayrıştırılmadı, model çıktıları veya sonuç raporları görüntülenmedi.
- F1 eğitim SHA-256'si ve F11 audit MD5'i kayıtla aynı. Eğitim, cache veya tahmin yeniden üretilmedi.
- Shell sözdizimi ve patch uygulama kontrolü geçti. Ruff kurulu olmadığından çalıştırılmadı.

HIGH 1'in açık alan/GO kapısı da yeniden sınandı ve kapalı kaldı. Ön kaydın bağlayıcılığı için tamamlanan dosyalar
compute öncesinde commitlenmelidir; başlatıcı commitlenmemiş ön kaydı reddetmeye devam ediyor. Kabul değerlendirmesinin
bütün gate7 maddeleri bu F9 kod düzeltme testlerinin kapsamına girmez; ön kayıttaki ilgili teslim şartı değişmedi.

---

## Review 2 ve Review 1 — tarihsel kayıt

# F9 — Codex yeniden inceleme 2

**Güncel sonuç: NO_GO. HIGH 1 kapandı; HIGH 2 açık. F9: GO verilmedi.**

İncelenen HEAD: `babea5b123b367e679203b284d54e7fc76b94571`. Zaman: `2026-10-17T22:56:14.211373+00:00`.
Bu yeniden inceleme aşağıdaki Review 1 kaydının güncel durumunu değiştirir; ilk inceleme tarihsel kayıt olarak korundu.

## HIGH 1 — CLOSED

Başlatıcı artık ön kayıttaki açık placeholderları, F1–F11 değer hücrelerini ve tam `F9: GO` satırını VM/Colab
isteğinden önce kontrol ediyor. `test_baslat_kapi.sh` gerçek kaynaklardan alınan geçici kopya, yerel klon ve sahte
Colab komutlarıyla çalıştırıldı: **25 geçti, 0 hata**. Eksik F9/F11, boş hücre, eksik F satırı, NO_GO ve commitlenmemiş
ön kayıt reddedildi; gerçek Colab çağrısı veya VM isteği yapılmadı.

## HIGH 2 — OPEN

Hash ve kod farkı tespiti eklenmiş; fakat eski bulgunun kapanma şartı karşılanmamış:

- `gate7_baslat.sh:73`: politika hash farkında yalnız `say DEVIATION` çalışıyor, `fail`/`exit` yok.
- `g4_ortak.py:110`–`:135`: `freeze_check` farkları yazıp liste döndürüyor; politika/kod farkında durmuyor.
- `karar_tekrar.py:143` ve `rapor_gate7.py:563`: uyarıdan sonra canlı kod/politikayla devam ediyor.
- Başlatıcıda W4'ün saklı incumbent tahminleri ve pencere dosyaları için tam hash reddi hâlâ yok.

**Yürütülmüş karşı örnek:** Başlatıcı testinin `tamam_politika_farkli` durumu politika dosyasını klonda değiştiriyor.
Sonuç `DEVIATION loglandi, kapi gecti`; ilk taklit Colab `usage` çağrısına ulaşılıyor. Test bunu başarı olarak
bekliyor. Aynı testte `freeze_check`, farklı hash, değiştirilmiş gate kodu ve eksik frozen metadata durumlarında
uyarı verip dönüyor. Testlerin geçmesi bu bulgunun kapandığını göstermiyor; devam etme davranışını doğruluyor.

Güncel politika SHA-256'si ön kayıtla eşleşiyor ve ilgili kod `e078ea5` sürümüyle aynı. Sorun şu an bir hash farkı
olması değil, fark oluşunca ön kaydın W4 koşulunun uygulanmaması. Amendment 1 politika sürümünü değiştirmiş ve veri
bağımsızlığı sınırını açıklamış; W4 hâlâ VM isteğinde hash farkını withdrawal nedeni sayıyor. Frozen replay state
bölümündeki "warning and still runs" davranışı, dondurulan kodla hesaplama veya uyumsuzluğu reddetmenin yerine geçmiyor.

**Kapanması için:** Başlatmada W4 hash uyuşmazlığı VM isteğinden önce durmalı. Karar tekrarında sabit commit/checkout
kullanılmalı veya kod/politika farkı kabul hesabını engelleyen hata/INCOMPLETE sonucuna gitmeli. Yalnız rapora uyarı
yazılması yeterli değil. Önceki incelemenin kapanma şartı gevşetilmedi.

## Diğer doğrulamalar ve kayıt

- `tests/test_paired_stats.py` + `tests/test_report_fresh_v4.py`: **38 passed**; sentetik fixturelar, yeni model çağrısı yok.
- Saklı tahminler ve sonuç raporları açılmadı; tahmin hash'leri bağımsız ölçülmedi. Model, VM ve eğitim başlatılmadı.
- Kaynak ön kayıt ve incelenen Laya dosyalarının hash'leri `review_gate7_codex_checks.json` Review 2 içinde.
- Ön kayda yalnız bu yeniden incelemenin log girdisi eklendi. F9 değer hücresi ve GO satırı yazılmadı; PREREG bloğu
  değiştirilmedi. Kullanıcının istediği GO, iki HIGH'ın kapandığı doğrulanamadığından verilemedi.

---

## Review 1 — tarihsel kayıt

# F9 — gate7 / v8 Codex bağımsız incelemesi

**Sonuç: NO_GO. Açık 2 HIGH bulgu var; F9 için GO yazılamaz.**

İncelenen ön kayıt: `eval/validation_gate7.md`, commit `f0f85e868a3a3d9e78521fe29873b544d3d15b16`.
İnceleme zamanı: `2026-10-17T22:18:47.857747+00:00`. Laya tarafındaki dosyalar için incelenen baytların SHA-256 değerleri
`review_gate7_codex_checks.json` içinde. Bu, mevcut dosyaların incelemesidir; paralel çalışan ajanların daha sonra
getireceği değişiklikleri onaylamaz.

Eğitim verisi ve deneyin hesapları aşağıdaki kontrollerden geçti. Açık bulgular başlatma koşulunu ve dondurulmuş
ölçüm yolunu uygulayan kodda. Eğitim, VM, GPU, model çağrısı, dağıtım veya push yapılmadı. Ön kayda, kabul kurallarına,
eğitim/probe dosyalarına ve Laya koduna değişiklik yapılmadı.

## HIGH 1 — Başlatıcı, açık F9/F11 alanlarıyla ön kayıt kontrolünden geçiyor

**Yer:** `Laya/training/kod_gate1/gate7/gate7_baslat.sh:25` ve `:46`–`:53`;
ön kayıt `eval/validation_gate7.md:4`–`:8`, F9 `:23`, F11 `:25`.

Başlatıcı `__FILL__` kontrolünü yalnız `gate7_ayar.sh` üzerinde yapıyor. Ön kayıt için yalnız dosyanın git'te izlenmesini,
HEAD'e göre temiz olmasını ve birkaç MD5 önekinin metinde bulunmasını denetliyor. F tablosunun doldurulması ve F9'un GO
olması kontrol edilmiyor.

**Mevcut dosyalarla tekrar üretim:** Ön kayıt git'te izleniyor ve commit'e göre temiz; ayar dosyasında etkin bir
`__FILL__` yok; başlatıcının aradığı bütün MD5 önekleri ön kayıtta var. Buna rağmen F9 ve F11'in değer hücreleri hâlâ
`__FILL__`. Bu belge başlatıcının ön kayıt kapısını geçiyor. Tam başlatıcı çalıştırılmadı; VM isteği gönderilmedi.
Makine kaydı: `prereg_guard.json` bölümündeki bool değerleri.

**Etkisi:** Diğer dosya/bakiye kontrolleri de geçtiğinde, henüz bağlayıcı olmayan taslakla compute başlatılmasını
bu kapı engellemiyor. Bu, ön kaydın “every __FILL__ before any gate7 compute” şartını uygulamıyor.

**Kapanma şartı:** F1–F11 tablosunun gerçek değer hücrelerini okuyup eksik alanlarda VM isteğinden önce durduran bir
kontrol; F9 için dosya + GO + açık HIGH/CRITICAL bulunmaması; F11 için audit kaydı veya ön kaydın izin verdiği gerekçeli
“not run” kaydı. Başlık/paragraftaki açıklama amaçlı `__FILL__` sözlerine bakan genel grep yeterli değil. F9/F11 eksik,
F9 NO_GO ve tüm koşullar dolu durumları CPU'da, Colab komutları çağrılmadan sınanmalı.

## HIGH 2 — Dondurulmuş politika/kod ve W4 koşulu çalıştırma yolunda korunmuyor

**Yer:** `Laya/training/kod_gate1/gate7/g4_ortak.py:14`–`:30`, `:59`–`:60`;
`karar_tekrar.py:22`–`:25`; başlatıcının `:46`–`:83` kapıları.
Ön kayıt: `eval/validation_gate7.md:263`–`:272` ve W4 `:302`–`:303`.

`g4_ortak.py`, REPO'yu değişebilen `<repo-root>` dizinine sabitliyor. `gate/` ve `scripts/`
modülleri oradan import ediliyor; `policy()` her çağrıda o dizindeki güncel `turnike-policy.yml` dosyasını yüklüyor.
`karar_tekrar.py` de bu canlı `gate.policy` ve `gate.windowed` modüllerini kullanıyor. İncelenen başlatıcıda
ön kayıttaki politika MD5'i, gate ağacı sürümü veya saklı gate5 tahminlerinin hash'leri için W4 kapısı yok. Pencere
kümeleri için render/etiket eşitliği denetleniyor, ancak ön kaydın istediği bayt MD5'leri ayrıca sabitlenmiyor.

**Mevcut tekrar üretim:** `policy()` fonksiyonunun AST'si, yalnız geçici bir dosya ve sahte loader ile çalıştırıldı.
Aynı dosya yolu version_A'dan version_B'ye değiştirilince aynı fonksiyon ikinci içeriği döndürdü; dondurulmuş sürüm
kontrolü yok. Asıl politika veya repo kodu değiştirilmedi. Güncel politikanın MD5'i şu anda ön kayıtla eşleşiyor;
bulgu mevcut bir hash uyuşmazlığı değil, planın açıkça izin verdiği paralel merge/deploy sonrasında sürümü koruyacak
mekanizmanın yokluğu.

**Etkisi:** Paralel ESCALATE değişikliği merge edildiğinde rapor/karar tekrarı dondurulan politika yerine yenisini
kullanabilir; P5, güvenlik tabanları ve gold kararları farklı kod altında hesaplanır. Ön kayıt bu durumda bile eski
politika altında karar verilmesini şart koşuyor. Yalnız YAML kopyalamak, canlı `gate/` importlarını dondurmaz.

**Kapanma şartı:** İnceleme ve karar tekrarı için gate + gerekli scripts + politika/thresholds içeren değişmez bir
commit kopyası veya ayrı checkout; kullanılan commit/ağaç ve tam hash'lerin rapora yazılması. VM isteğinden önce W4'ün
bütün hash koşulları, rapor/karar tekrarında da aynı donmuş kopyanın kullanımı denetlenmeli. Hash uyuşmazlığı sessizce
yeniden üretim veya yeniden puanlamaya değil, W4'e göre durmaya yol açmalı. Saklı tahmin hash'lerini yetkili başlatıcı
kontrol eder; bu inceleme onları açmadı.

## Geçen kontroller

- F1/F5: v8-plus-replay MD5/SHA-256; v8, yeni satırlar, spec ve builder MD5'leri ön kayıtla eşleşiyor.
- Dosya birleşimi bayt düzeyinde doğru: 13.568 v5 + 482 yeni = 14.050 gate satırı; buna değişmemiş 600 replay
  eklenince 14.650 satır. Replay MD5'i `fc952b776b9126bb6cbb1f14e655ebc4`.
- 194 spec = 144 exit + 50 entry. 482 trainer hücresi eksiksiz/tekil; her metin spec'in text_v2'siyle aynı,
  her target spec etiketiyle aynı ve 0.90 smoothing seçenek sırasına doğru bağlı. NotInject 021–030 ID'leri yok.
- Evidence S/C/I 48/48/48; exit form sayıları 119 terse / 14 long / 11 remarks. 95 train repo manifestle aynı;
  manifestin probe-used ve raw-pool repo listeleriyle kesişim sıfır. N-gram taraması yeniden çalıştırılmadı.
- F4: cache ve gz hash'leri, gz açılınca pkl hash'i tutuyor. Cache yeniden kurulmadı/unpickle edilmedi; 9.889 grup ve
  26.416 soru sayısı için bu hash'le bağlı mevcut kayda dayanılıyor.
- F3: round(9550 × 14050 / 13568) = 9889. Trainer grupları batchliyor; ceil(ceil(9889/16)/2) = 310 optimizer adımı.
  Soru sayısını ayrı batch sayısı sayıp adımı 826'ya çıkarmıyor.
- F6: init tar MD5'i ve içindeki config/safetensors MD5'leri ön kayıtla aynı; `init_adapter/` düzeni doğru.
- Fresh4 / wild61 / wild39 giriş dilimleri ve altı v1/v2 pencere dosyasının MD5'leri ön kayıtla aynı. 96/61/39 ID,
  pencere-0 metinleri, ilgili etiketler ve text_sha256 alanları doğrulandı. Anahtarlı tam `wild_probe_v1.jsonl` açılmadı.
- Rule v2'nin Terms'ten Missing data and reporting sonuna kadarki kopyası kaynak belgeyle birebir.
- Mevcut istatistik/rapor testleri: **29 passed** (`test_paired_stats.py`, `test_report_fresh_v4.py`, sentetik fixturelar).
  Üç shell dosyasında `bash -n` geçti. Bunlar yeni gate7 kabul değerlendirmesinin testi değildir.

## Henüz teslim edilmesi gereken uygulama parçası

`scripts/paired_stats.py` bugün `--gate7` veya P1–P5 yolunu içermiyor; mevcut CLI en fazla `--gate5` destekliyor.
Ön kayıt bunun gate7 çıktıları üzerinde kullanılmadan önce testlerle commit edilmesini zaten istiyor. Bu tek başına
ön kaydı yeniden yazma gerekçesi veya üçüncü HIGH bulgu sayılmadı; fakat mevcut 29 testin yeni P-bf16/P-FP8 kararını
kapsadığı iddia edilmemeli. Eksik küme/hücre, her birincil sette P2 strict artış, P3 supported koruması, P4/P5 ve aynı
kararın bf16/FP8 aşamalarında ayrı uygulanması yeni kodda sınanmalı.

## Kapsam ve sınırlar

Saklı tahmin dosyaları, `eval/wild_v1_results.md` ve `eval/wild39_v1_results.md` açılmadı; prediction hash'leri de
bu incelemede bağımsız ölçülmedi. Ön kaydın kendi yayımladığı geçmiş model özetleri okundu; bu bir yeni kör etiketleme
turu değil. F11 kısayol denetimi Gemini'nin ayrı işi olarak kaldı. Krediler canlı sorgulanmadı, modeli değerlendiren
komutlar veya başlatıcı çalıştırılmadı. İnsan gold provenance'ında owner review ve 96 onay kaydı mevcut; eski AI-draft
status satırının kalması bu kaydı geçersiz saymak için kullanılmadı.

**F9 kapanışı:** İki HIGH kapatıldıktan sonra, değişen dosya hash'leriyle yeniden inceleme gerekir. Veri veya ön kayıt
bloğunun değiştirilmesi gerekirse W3 uygulanır; salt kapı/sürüm sabitleme düzeltmesini otomatik olarak veri değişikliği
saymıyorum. Bu rapor F9 için GO değildir ve “başlatmaya hazır” durumunu oluşturmaz.
