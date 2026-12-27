# report-watch

Her sabah BI raporlarını tek tek açıp kontrol etmek yerine bu agent'ı çalıştır. MicroStrategy, Power BI ve Tableau raporlarını okur, sorun arar ve tek sayfalık bir HTML özet çıkarır. Sorunlu raporlar en üstte, sebebiyle birlikte listelenir.

![Örnek özet](docs/ornek.jpg)

Tamamen kendi bilgisayarında çalışır. Yapay zekâ servisi veya ücretli bir API kullanmaz; kararları kurallar ve basit istatistikle verir. Rapor verisi bilgisayarından çıkmaz.

## Hemen dene

Python 3.12 ile geliştirildi ve test edildi.

```
pip install -r requirements.txt
python -m reportwatch demo --open
```

Demo, üç BI aracını taklit eden yerel bir sunucu açar, 10 sahte raporu kontrol eder ve özeti gösterir. Raporların 7'si bilerek bozulmuştur.

## Neleri kontrol eder

| Kontrol | Yakaladığı durum |
|---|---|
| Rapora erişim | Rapor silinmiş, yetki yok, sunucu kapalı |
| Yenileme | Son yenileme başarısız veya bu sabah hiç yenilenmemiş |
| Güncellik, Eksik gün | Veri eski kalmış veya arada gün atlanmış |
| Satır sayısı, Kolonlar | Rapor boş, kolon silinmiş ya da eklenmiş |
| Hatalı değer | `#DIV/0!`, `#N/A`, sayı yerine metin |
| Boş değer | Boş hücre oranı normalin üstüne çıkmış |
| Mükerrer satır | Aynı veri iki kez yüklenmiş |
| Sınır | Negatif ciro gibi tanımlı sınırı aşan değerler |
| Alışılmadık değer | Toplam, normal seviyesinden belirgin sapmış |
| Kırılımlar | Bir bölge veya mağaza kaybolmuş ya da tek başına çökmüş |
| Geçmiş değişimi | Kapanmış günlerin rakamları sonradan değişmiş |

Günlük veride her gün, önceki haftaların aynı günüyle karşılaştırılır; böylece hafta sonu düşüşü alarm üretmez. Hafta sonu verisi gelmeyen raporlar kendiliğinden tanınır. Tarih kolonu olmayan raporlar önceki sabahların kayıtlarıyla karşılaştırılır, bu yüzden bazı kontroller ilk günlerde "Atlandı" görünür.

## Nasıl çalışır

![Mimari](docs/mimari.png)

## Kendi raporlarını bağla

1. `config.example.yaml` dosyasını `config.yaml`, `.env.example` dosyasını `.env` olarak kopyala. İkisi de git'e gönderilmez.
2. `.env` içine giriş bilgilerini, `config.yaml` içine raporlarını yaz.
3. Kolon adlarını görmek için: `python -m reportwatch columns "Günlük Satış"`
4. Kontrolü çalıştır: `python -m reportwatch run --open`

Bir rapor için yalnızca `name`, `source` ve rapor kimliği zorunludur. `date_column`, `key`, `segments` ve `metrics` eklendikçe kontroller güçlenir.

### Gereken izinler

| Araç | Gereken |
|---|---|
| MicroStrategy | Library adresi, proje ID'si, REST API'ye erişebilen kullanıcı. Prompt'lu raporların prompt'suz bir kopyası gerekir. |
| Power BI | Entra ID uygulaması (service principal). Yönetici "service principals can use Power BI APIs" ve "Dataset Execute Queries REST API" ayarlarını açmalı, uygulama workspace'e eklenmeli. RLS veya SSO kullanan dataset'ler service principal ile sorgulanamaz. |
| Tableau | Personal access token. Extract yenileme durumunu görmek için site yöneticisi izni gerekir. |
| Dosya | İzin gerekmez. API erişimi alınamıyorsa raporu Excel/CSV olarak bir klasöre abone et, `type: file` ile oku. |

Şirket verisine API ile bağlanmadan önce BI yöneticinden onay al.

## Her sabah otomatik çalıştır

```powershell
powershell -ExecutionPolicy Bypass -File scripts\register_task.ps1 -Time 08:30
```

Windows Görev Zamanlayıcı'ya bir görev ekler ve özeti tarayıcıda açar. Bilgisayar o saatte kapalıysa açılınca çalışır. Kaldırmak için aynı komuta `-Remove` ekle.

## Yanlış alarm gelirse

- **Değişiklik kalıcıysa** (yeni fiyat seviyesi, kapanan mağaza, silinen kolon): `python -m reportwatch accept "Rapor Adı"`. O günkü hal yeni normal sayılır.
- **Rapor doğal olarak oynaksa:** o rapora daha yüksek `warn_pct`, `fail_pct` veya `sensitivity` yaz.
- **Resmî tatilse:** tarihi `settings.holidays` listesine ekle.

## Ne kadar güvenilir

`python scripts/evaluate.py` her oynaklık seviyesi için 150 simüle rapor üretir ve her birine tek tek hata enjekte eder:

| Verinin günlük oynaklığı | %5 | %10 | %15 |
|---|---|---|---|
| Sağlam raporda yanlış alarm | %0 | %3,3 | %4 |
| Cironun %65 düşmesini yakalama | %100 | %89 | %60 |
| Tek bölgenin %90 düşmesini yakalama | %100 | %98 | %75 |
| Diğer 8 hata türü | %100 | %100 | %100 |

Oynaklığı yüksek metriklerde ani düşüşlerin bir kısmı normal dalgalanmadan ayırt edilemez. Bu raporlarda `sensitivity: 3` daha çok yakalar, daha çok da yanlış alarm verir.

**Henüz gerçek bir sunucuda denenmedi.** Bağlantılar resmî API dokümanlarına ve MicroStrategy'nin açık kaynak kütüphanesindeki yanıt yapısına göre yazıldı, taklit sunucuyla test edildi. İlk gerçek bağlantıda küçük uyarlamalar gerekebilir.

Agent yalnızca verinin bozulup bozulmadığını anlar. Rakamların iş mantığı açısından doğru hesaplanıp hesaplanmadığını bilemez.

## Geliştirme

```
pip install -r requirements-dev.txt
python -m pytest -q
```

| Yer | Görev |
|---|---|
| `reportwatch/connectors/` | Her BI aracı için bir bağlantı |
| `reportwatch/checks.py` | Tüm kontroller |
| `reportwatch/history.py` | Önceki sabahların özeti (SQLite, yalnızca toplamlar) |
| `reportwatch/demo/` | Sahte veri ve taklit BI sunucusu |

`run` komutu sorun yoksa 0, sorunlu rapor varsa 1, ayar hatasında 2 koduyla biter.
