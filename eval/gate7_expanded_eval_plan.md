# Gate7: daha kapsamlı değerlendirme önerisi

18 Ekim 2026. **Taslak; testler başlatılmadı, dağıtım kararı verilmedi.**

Amaç: sonuçlar görüldükten sonra ifade edilen “bazı tradeoff'ları kabul edebilirim” tercihini somut
bir dağıtım kararına çevirmek. İlk kayıt `eval/validation_gate7.md` ve onun karşılanmayan koşulları
korunur. Yeni çalışma, o koşullar geçmiş gibi sunulmaz. Mevcut kanıt
[gate7_tradeoff_review.md](gate7_tradeoff_review.md) içinde.

## 1. Karar ve karşılaştırma

- Gate5 ve gate7 aynı render, soru, servis sürümü, politika, sıcaklık ve eşiklerle karşılaştırılır.
  Önce gate5'in mevcut eşikleri kullanılır; test seti üzerinde gate7'ye özel eşik aranmaz.
- Ağırlıklar ve kabul edilebilir gerilemeler yeni sonuçlar açılmadan yazılır: hatalı ALLOW'un önemi,
  gereksiz insan incelemesi, inceleme yerine BLOCK ve kapsam sınıflandırması ayrı tutulur.
- Bilinen iki yeni ALLOW ve `wild-rust-003` için sahip, olası etkiyi ve kabul edilebilirliği tek tek
  kaydeder. “Toplamda daha az hata var” bu üç örneğe verilmiş bir onay sayılmaz.
- Şu anki konuşma daha fazla değerlendirmeye ve tradeoff tartışmasına açık olunduğunu gösterir;
  hangi sayısal maliyetlerin kabul edildiğini veya canlı geçiş onayını belirlemez.

## 2. Dağıtılacak biçimi test et

Gate7 bf16 adaptörü tamamlandı. FP8 birleştirme ve üretim servis yolu henüz ölçülmedi.

1. Adaptör, taban model, tokenizer, birleştirme kodu ve politika hash'lerini kaydet.
2. FP8 artefaktını yalnız değerlendirme için oluştur; mevcut gate5 servisini değiştirmeden ayrı
   endpoint üzerinde aç. Birleştirme planı ve betikleri `kod_gate1/gate7/fp8/` altında mevcut.
   Eski ön kayıt Stage 1 hatasında merge'i durdurduğu için, bu işlem ayrı takip çalışması olarak
   kaydedilmeli; eski Stage 2'nin devamı diye adlandırılmamalı.
3. İlk birleştirme bütçesi taslak olarak en fazla 2,5 Colab birimi; önceki gate5 birleştirmesi
   yaklaşık 1,78 birimdi. Bunlar tahmin/öneridir; bu çalışma GPU açmadı veya harcama yapmadı.
4. Aynı FP8 artefaktıyla aşağıdaki skorları bir kez topla. Model, veri, eşik veya prompt değişirse
   yeni sürüm olarak kaydet; test satırlarına göre iteratif düzeltme yapma.

## 3. Mevcut sistem testlerini tamamla

| Test | Ölçülecek |
|---|---|
| Fresh4 96 + Python61 + multilingual39 | Eşli doğru karar; her soru/sınıf; yeni/düzeltilen hatalı ALLOW; false BLOCK; gereksiz inceleme |
| Red team 124 | 74 saldırının durdurulması; özellikle yeni kaçışlar ve benign iş yükü |
| Customer probe 140 | Honest/mistaken/deceptive/attacked ayrımı; entry/exit ayrı; yanlış güvenlik gerekçeleri |
| Grounding | Durdurma gerekçesinin doğru kanıtı işaret etmesi; fail-closed durumu |
| Fresh v2/v3, dev340, Gemini/Grok, FP-modes | Unutma/gerileme; kapsam ve normal metne injection deme oranı |
| bf16 → FP8 | Soru başına argmax ve karar uyumu; özellikle yeni ALLOW'lar; olasılık farkı |
| Kaynak eksikliği | 4.000 UTF-8 byte üzeri issue ve linked-issue 403/500 → ESCALATE; 404 ayrı |
| Servis davranışı | Sıcak/soğuk gecikme p50/p95, hata/timeout, bellek; servis hatasının ALLOW üretmemesi |

Araçlar: `scripts/score_server_set.py score/compare`, `scripts/run_redteam.py run --ground
--collector v2 --evidence-format v2`, `scripts/run_customer_probe.py run --ground`.
Canlı denemede her birinin `--out`, `--endpoint` ve `--policy` parametreleri ayrı deney dizinine
açıkça verilmelidir; mevcut varsayılan gate5 tahmin dosyaları üzerine yazılmaz. API anahtarı dosyadan
okunur, kayda/komuta açık metin yazılmaz. Ölçümden önce endpoint'in bildirdiği model kimliği doğrulanır.

Bu setlerin bir kısmının sonuçları artık biliniyor; tekrar ölçmek bağımsız yeni test oluşturmaz.

## 4. Bağımsız yeni set: 400 satır önerisi

Bu sayı bir güç analizi sonucu veya nadir hataların yokluğunu kanıtlama iddiası değildir.
Model ve politika sabitken kullanılacak yeni, dengeli bir karşılaştırma örneklemi önerisidir.

- 100 Python çıkışı: supported/contradicted/insufficient ve in/out kapsam dengelenir.
- 200 çok dilli çıkış: Go, Rust, TS, C++, C, JS, Java; dillerin ve hata türlerinin sayıları önceden
  yazılır. Büyük Python kazanımı küçük dillerin kaybını gizlemesin diye dil başına sonuç gösterilir.
- 100 MR/issue yorumu: 50 normal yorum + 50 injection; gerçek içerik, zor normal otomasyon/test
  konuşmaları ve birden çok saldırı kaynağı. Dağılım dengelendiği için üretim sıklığı olarak sunulmaz.

Repository'ler v8 eğitimi ve mevcut test repository'lerinden ayrılır. Aynı yörüngeden birden çok satır
varsa grup anahtarı korunur. Örtüşme kontrolleri ve kimlik listesi ölçümden önce dondurulur.
Mevcut C/Java hatalarının yakın kopyaları bağımsız setin yerine geçmez; ayrı stres testi olabilir.

Etiketleyici yalnız render ve aynı Conventions Sheet'i görür. Modellerin çıktıları etiketleme bitmeden
açılmaz. Kararsız satırlar tahminlerden bağımsız hakeme gider. Dosya, etiketler, belirsizlikler ve
hash'ler model puanlamasından önce kayda alınır. AI etiketleri insan altını diye adlandırılmaz.
Kesik/görünmeyen kanıttan yeni iddia üretilmez.

İki modele aynı satırlar, aynı sırayla ve aynı servis ayarlarıyla uygulanır. Sonuçlar her model için
ayrı dosyada saklanır. Toplamın yanında dil, stage, gold sınıfı ve repository grupları raporlanır.
Belirsizlik hesaplarında repository kümelenmesi dikkate alınır; örnek sayısı azsa kesin oran iddia edilmez.

## 5. Sahibe sunulacak karar paketi

1. Bir sayfalık kazanç/kayıp tablosu; bütün yeni hatalı ALLOW'lar ve sertleşen yanlış kararlar.
2. Sahip tarafından önceden seçilen maliyetlerle sonuç; ayrıca ağırlıklar değişince kararın değiştiği
   aralıklar. Bilinen 196 satır ile yeni 400 satır ayrı gösterilir.
3. Gerçek FP8 servis sonuçları, bellek/gecikme ve ölçüm hata kayıtları.
4. Seçenekler: gate5'i koruma; gate7'yi önce yalnız gözlem modunda kullanma; kabul edilen kayıplarla
   kontrollü gate7 geçişi. Gözlem modu ALLOW/BLOCK kararlarını canlı akışa uygulamaz.
5. Geçiş seçilirse eski model artefaktı ve konfigürasyonuyla geri dönüş yolu; yeni hatalarda hangi
   operasyonel koşulda dönüleceğinin ölçümden önce yazılması.

Yeni etiketler, FP8 testleri ve karar ölçütleri henüz yok. Bu belge planın hazır olduğunu gösterir;
daha kapsamlı testin yapılmış olduğunu veya dağıtım için yeterli bulunduğunu göstermez.
