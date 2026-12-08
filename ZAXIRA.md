# 💾 Zaxira va tiklash moduli (aiogram 3 + SQLite)

Istalgan Telegram botga ulanadigan tayyor modul. U ikki ish qiladi:
- bazani **yopiq Telegram kanalga** avtomatik zaxiralaydi;
- server almashsa yoki baza o'chib ketsa, **o'sha kanaldagi fayllardan tiklaydi**.

Bitta fayldan iborat: `zaxira.py`. Qo'shimcha kutubxona kerak emas, faqat `aiogram`.

---

## 📂 Zaxira qayerga tushadi

| Nima | Qayerda |
|---|---|
| **Zaxira fayllari** | Siz ulagan **yopiq Telegram kanalda**. Fayllar o'chmaydi, eskilari ham qoladi. |
| Fayl nomi | `BOTNOMI-zaxira-2026-12-07_17-09.tar.gz` (yoki `.tar.gz.001`, `.002` …) |
| Ichida | `bot.db` (bazaning to'liq nusxasi) + `manifest.json` (bot nomi, sana, foydalanuvchilar soni) + `extra_dirs` papkalari (rasmlar va h.k.) |
| Serverdagi baza | `db_path` (masalan `/data/bot.db`) |
| Tiklashdan oldingi baza | `/data/bot.db.tiklashdan-oldin`. Tiklashda adashsangiz, shundan qaytarasiz. |
| Modul sozlamalari | Bazaning o'zida, `zaxira_settings` jadvalida (kanal ID, necha soatda, oxirgi zaxira). Shuning uchun tiklagandan keyin **zaxira kanali ham o'zi qayta ulanadi**. |
| Vaqtinchalik fayllar | `/tmp/zaxira-…`, `/tmp/tiklash-…`. Ish tugagach o'chiriladi. |

**Nega qismlarga bo'linadi?** Telegram bot 20 MB dan katta faylni yuklab ololmaydi.
Shuning uchun arxiv 19 MB lik qismlarga bo'linadi: `.001`, `.002` …

---

## ⚙️ Qanday ishlaydi

### Zaxira olish
1. Botni yopiq kanalga **admin** qilib qo'shasiz.
2. Bot adminlarga **«💾 Zaxira kanali qilib ulash»** tugmasini yuboradi. Bosasiz.
   (Yoki qo'lda ulash: `/zaxirakanal -1001234567890`.)
3. Kanal ulanishi bilan darhol birinchi to'liq zaxira tushadi.
4. Keyin har **6 soatda** (sozlanadi: 1/3/6/12/24) yangi zaxira avtomatik tushadi.
5. Zaxira olib bo'lmasa (bot kanaldan chiqarilgan bo'lsa va h.k.), adminlarga ogohlantirish keladi va 30 daqiqadan keyin qayta uriniladi.
6. Baza **SQLite backup API** bilan nusxalanadi, shuning uchun bot ishlab turganda ham nusxa buzilmaydi.

### Tiklash
1. Botga `/tiklash` yozasiz. Yozmasangiz ham bo'ladi: fayllarni forward qilsangiz, tiklash o'zi boshlanadi.
2. Kanaldan kerakli zaxiraning **barcha qismlarini** forward qilasiz.
3. Bot fayllarni yuklab oladi, birlashtiradi, ochadi va tekshiradi:
   - bu shu botning zaxirasimi (`name` mos kelishi kerak);
   - baza buzilmaganmi (`PRAGMA quick_check`).
4. Bot ko'rsatadi: **zaxirada N foydalanuvchi / hozirgi bazada M**. Zaxirada kamroq bo'lsa, ogohlantiradi.
5. **✅ Tiklash** tugmasini bosasiz. Hozirgi baza `…tiklashdan-oldin` nomi bilan saqlab qo'yiladi va baza **darhol** almashtiriladi.
   Bot qayta ishga tushmaydi, shuning uchun Render, Railway va Docker'da bir xil ishlaydi.
6. `on_restored` berilgan bo'lsa (masalan `init_db`), u chaqiriladi va eski zaxiraga yangi ustunlar qo'shiladi.

### Buyruqlar (faqat adminlar uchun)
| Buyruq | Vazifasi |
|---|---|
| `/zaxira` | Hozir zaxira olib, kanalga yuborish |
| `/zaxirakanal -100…` | Kanalni ID orqali ulash |
| `/zaxiraholat` | Kanal, oraliq va oxirgi zaxira holati |
| `/tiklash` | Zaxiradan tiklashni boshlash |
| `/bekor` | Tiklashni bekor qilish |

---

## 🔌 Boshqa botga ulash (3 qator)

`zaxira.py` ni bot papkasiga qo'ying va:

```python
from zaxira import Zaxira

z = Zaxira(bot, db_path=DB, admin_ids=ADMIN_IDS, name='mybot',
           extra_dirs={'ads': ADS_DIR},   # ixtiyoriy: bazadan tashqari papkalar
           on_restored=init_db)           # ixtiyoriy
dp.include_router(z.router)    # 1) boshqa router/handlerlardan OLDIN

async def main():
    z.apply_pending()          # 2) init_db() dan OLDIN
    init_db()
    asyncio.create_task(z.loop())   # 3) avtomatik zaxira
    await dp.start_polling(bot)
```

To'liq ishlaydigan misol: `misol_bot.py`.

**Parametrlar:**
- `name`: bot nomi. Har bir botga **alohida** nom bering, shunda boshqa botning zaxirasi adashib tiklanmaydi. Nom keyin o'zgarsa, eski zaxiralar tiklanmaydi.
- `users_table`: foydalanuvchilar jadvali (standart `users`). Foydalanuvchilar soni shundan olinadi.
- `default_hours`: necha soatda zaxira olinadi (standart 6).
- `tz_offset`: vaqt mintaqasi (standart O'zbekiston, `5*3600`).

---

## ⚠️ Muhim
- **Kanal yopiq bo'lsin.** Zaxirada foydalanuvchilar ma'lumotlari bor.
- **Serverda doimiy disk bo'lsin** (Render: Disk → `/data`; Railway: Volume). Disk bo'lmasa, har deployda baza o'chadi.
  Kanaldagi zaxira saqlanib qoladi, lekin har safar qayta tiklashga to'g'ri keladi.
- Server almashtirganda: avval eski serverda `/zaxira`, keyin eski serverni **to'xtatasiz**
  (bitta token ikki joyda ishlamaydi), yangisida `/tiklash`.
- Yangi, bo'sh serverda `/zaxira` bosmang. Bo'sh baza zaxirasi kanalga tushadi va adashtirishi mumkin.
  Shunday bo'lib qolsa, tiklashda **eski sanadagi**, foydalanuvchisi ko'p zaxirani tanlang.
- Baza bitta faylli SQLite bo'lishi kerak. PostgreSQL yoki MySQL uchun bu modul mos emas.

---

## 🤖 Boshqa chatda Claude'ga berish uchun tayyor matn

> Menda aiogram 3 + SQLite Telegram bot bor. Ilova qilingan `zaxira.py` modulini
> botimga ula: `Zaxira(bot, db_path=..., admin_ids=..., name='...')` obyektini yarat,
> `dp.include_router(z.router)` ni boshqa handlerlardan oldin qo'sh,
> `main()` da `init_db()` dan oldin `z.apply_pending()` ni chaqir va
> `asyncio.create_task(z.loop())` ni ishga tushir. `on_restored=init_db` ni ber.
> Bot fayllari (rasmlar va h.k.) alohida papkada bo'lsa, ularni `extra_dirs` ga qo'sh.
> README.md dagi ko'rsatmalarga amal qil.

(Chatga `zaxira.py` va `README.md` ni ham biriktiring.)
