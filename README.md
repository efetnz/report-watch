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

Demo, üç BI aracını taklit eden yerel bir sunucu açar, 11 sahte raporu kontrol eder ve özeti gösterir. Raporların 8'i bilerek bozulmuştur.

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
| Veritabanı karşılaştırması | Rapordaki rakam, yazdığın kontrol SQL'inin sonucuyla tutmuyor (isteğe bağlı) |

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

## Rakamları veritabanından doğrula

Diğer kontroller "bu rakam normal görünüyor mu?" diye bakar. Kontrol SQL'i "bu rakam doğru mu?" sorusunu cevaplar ve istatistiğin göremeyeceği kadar küçük farkları da bulur:

> 'Ciro' tutmuyor (20 karşılaştırmada 1 fark). 26.12.2026, Ege: raporda 311.132, veritabanında 338.187 (%8,00 eksik).

```yaml
databases:
  dwh: {url_env: DWH_URL}      # adres .env dosyasında durur

reports:
  - name: Günlük Satış
    # ...
    control:
      database: dwh
      days: 5                  # son 5 kapanmış gün
      tolerance_pct: 0.5
      sql: |
        SELECT tarih AS "Tarih", bolge AS "Bölge", SUM(ciro) AS "Ciro"
        FROM satis
        WHERE tarih >= :start AND tarih < :next_day
        GROUP BY tarih, bolge
```

- Kolonlara `AS` ile rapordaki adlarını ver. `metrics` içindekiler karşılaştırılır, diğerleri kırılım sayılır.
- Tarih sınırı zorunludur: `:start` ile birlikte `:next_day` (saat içeren kolonlarda da doğru çalışır) veya `:end` (son gün dahil).
- SQL'i raporun sorgusundan kopyalama, basitçe kendin yaz. Kopyalarsan sorgudaki hata iki tarafta da aynı çıkar ve görünmez.
- Yalnızca `SELECT` kabul edilir. Asıl güvence veritabanı kullanıcısının salt okunur olmasıdır.
- Rapor yenilenmemişse sorgu çalışmaz. Aynı sorguyu kullanan raporlar için sorgu bir kez çalışır.
- Bulut veritabanlarında sorgu ücretli olabilir. Tablo tarihe göre bölümlenmişse (partition) yalnızca son günler okunur.
- Haftalık ve aylık raporlarda henüz desteklenmez, "Atlandı" görünür.

Veritabanı sürücüsünü ayrıca kurman gerekir; örnek adresler `.env.example` içinde.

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

**Henüz gerçek bir sunucuda denenmedi.** Bağlantılar resmî API dokümanlarına ve MicroStrategy'nin açık kaynak kütüphanesindeki yanıt yapısına göre yazıldı, taklit sunucuyla test edildi. Kontrol SQL'i yalnızca SQLite üzerinde denendi. İlk gerçek bağlantıda küçük uyarlamalar gerekebilir.

Kontrol SQL'i yazılmayan raporlarda agent yalnızca verinin bozulup bozulmadığını anlar, rakamın doğru hesaplandığını bilemez. Kaynak tablodaki veri yanlışsa kontrol SQL'i de bunu göremez.

## Geliştirme

```
pip install -r requirements-dev.txt
python -m pytest -q
```

| Yer | Görev |
|---|---|
| `reportwatch/connectors/` | Her BI aracı için bir bağlantı |
| `reportwatch/checks.py` | Tüm kontroller |
| `reportwatch/control.py` | Kontrol SQL'i ve karşılaştırma |
| `reportwatch/history.py` | Önceki sabahların özeti (SQLite, yalnızca toplamlar) |
| `reportwatch/demo/` | Sahte veri ve taklit BI sunucusu |

`run` komutu sorun yoksa 0, sorunlu rapor varsa 1, ayar hatasında 2 koduyla biter.
