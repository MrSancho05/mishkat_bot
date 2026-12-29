# Mishkat | NTM — Ta'lim markazini boshqarish boti

> **Mishkat NTM** (nodavlat ta'lim muassasasi) uchun Telegram bot: yo‘qlama, dars mavzulari,
> uyga vazifa, to‘lov va qarzlar, guruhlar, talabalar va ota-onalar bilan aloqa — barchasi bitta
> botda, Google Sheets jadvallari bilan bog‘langan holda.

| Texnologiya | Vazifasi |
|---|---|
| **Python 3.10+** | Asosiy til (`asyncio`) |
| **Aiogram 3** | Telegram Bot API (routerlar, FSM, middleware) |
| **Google Sheets API** (`gspread`, `google-auth`) | Talabalar, guruhlar, ustozlar, sikl (oylik) jadvallari va yo‘qlama |
| **SQLite** (`aiosqlite`) | Foydalanuvchilar, rollar, qoralamalar, eskalatsiya holati, audit va boshqa ichki ma'lumotlar |
| **Google Gemini** (`google-genai`) | Ovozli va matnli AI yordamchi |
| **APScheduler** | Eslatmalar, yo‘qlama eskalatsiyasi, haftalik qarz eslatmasi, yil almashuvi |
| **python-dotenv** | `.env` sozlamalari |

---

## Mundarija

1. [Loyiha haqida](#1-loyiha-haqida)
2. [Tizimdagi barcha rollar va imkoniyatlar](#2-tizimdagi-barcha-rollar-va-imkoniyatlar)
3. [Asosiy funksional modullar](#3-asosiy-funksional-modullar)
4. [Loyiha tuzilishi](#4-loyiha-tuzilishi)
5. [Sozlash va serverga o‘rnatish](#5-sozlash-va-serverga-ornatish)
6. [Qo‘shimcha hujjatlar](#6-qoshimcha-hujjatlar)

---

## 1. Loyiha haqida

**Mishkat | NTM** markaz faoliyatini kundalik Telegram muloqotiga ko‘chiradi. Ustoz telefonidan
yo‘qlama qiladi, ota-ona farzandining darsga kelgani yoki kelmagani haqida darhol xabar oladi,
administrator esa to‘lov va qarzlarni Google Sheets jadvalida real vaqtda ko‘radi.

### Asosiy afzalliklar

- **SQLite birinchi.** Barcha o‘qishlar jadvalning mahalliy nusxasidan (`sheet_tabs`, `sheet_rows`), Google
  kutilmaydi. Har bir yozuv SQLite'ga va `sync_queue` navbatiga bitta tranzaksiyada tushadi, fon jarayoni uni
  Google Sheets'ga yetkazadi (qayta urinish, takror yozmaslik). Jadvalda qo‘lda qilingan o‘zgarish 1 daqiqa
  atrofida botga keladi. Holat va tugmalar: `/sync` (Admin).

- **SQLite ↔ Google Sheets bog‘lanishi.** Google Sheets markazning ochiq "ma'lumotlar bazasi":
  `Baza_Talabalar`, `Guruhlar`, `Ustozlar`, `Qiziquvchilar_Lidlar`, `Audit_Log` va har bir guruhning
  yillik/sikl varaqlari (`{Guruh}_{Yil}`). SQLite esa bot ichki holatini saqlaydi (foydalanuvchilar,
  rollar, AI qoralamalari, eskalatsiya bosqichlari, qisman to‘lovlar, sikl to‘lovi hisobi va h.k.).
  Ikki tomon sinxron ushlab turiladi: masalan, `Guruhlar.Holat` (muzlatish) ishga tushishda SQLite'ga
  ko‘chiriladi, jadvaldan o‘chirilgan lidlar SQLite'dan ham olib tashlanadi, talaba ma'lumoti
  o‘zgarsa u barcha varaqlarda yangilanadi (`sync_student_across_all_sheets`).
- **Ikki yozuvda o‘zbek tili.** Har bir xabar, tugma va eslatma **Lotin** va **Kirill** yozuvida
  (`ў, қ, ғ, ҳ` harflari bilan) tayyorlangan. Foydalanuvchi o‘z yozuvini tanlaydi (`🌐 Til`).
  Rasmiy imzo:
  - Lotin: **Mishkat NTM Ma'muriyati**
  - Kirill: **Мишкат НТМ Маъмурияти**
- **24/7 barqaror ishlash.** `systemd` xizmati sifatida ishlaydi; APScheduler uchun *watchdog*
  rejalashtiruvchi to‘xtab qolsa uni qayta ishga tushiradi, yo‘qolgan ishlarni qayta qo‘shadi.
  Google Sheets vaqtincha ishlamasa ham bot ishga tushadi va ishlar keyingi urinishda davom etadi.
- **Xavfsiz UX.** Ikki marta bosishdan himoya (`InFlightLockMiddleware`), "⏳ Yuklanmoqda..."
  holati, tugatilmagan jarayon (FSM) qulfi, uzun xabarlarni bo‘lib yuborish, HTML xatosida oddiy
  matnga o‘tish va Telegram flood-limitlarida qayta urinish.

---

## 2. Tizimdagi barcha rollar va imkoniyatlar

Rol `/start` paytida aniqlanadi (`app/handlers/start.py → _resolve_user_role`):
`ADMIN_IDS` / dinamik adminlar → **Admin**, kuzatuvchilar ro‘yxati → **Kuzatuvchi**,
`Ustozlar` varag‘i yoki SQLite → **Ustoz**, talaba/ota-ona yozuvlari → **Talaba / Ota-ona**,
qolganlar → **Mehmon**. Rollarga taklif havolalar (deep-link) orqali ham biriktiriladi.

### Umumiy matritsa

| Imkoniyat | 👑 Admin | 👨‍🏫 Ustoz | 🎓 Talaba | 👨‍👩‍👧 Ota-ona | 👁 Kuzatuvchi | 👤 Mehmon |
|---|:-:|:-:|:-:|:-:|:-:|:-:|
| Yo‘qlama qilish | ✅ (barcha guruhlar) | ✅ (o‘z guruhlari) | — | — | — | — |
| Dars mavzusi va reja | ✅ | ✅ | — | — | — | — |
| Uyga vazifa yuborish | ✅ | ✅ | — | — | — | — |
| To‘lovni tasdiqlash | ✅ | ✅ (o‘z guruhlari) | — | — | — | — |
| Qarzdorlar, qarz eslatmalari | ✅ | — | — | — | — | — |
| Talabalar va Zaxira | ✅ | — | — | — | — | — |
| Guruhlar, jadval, muzlatish | ✅ | — | — | — | — | — |
| Ustozlar / Adminlar / Kuzatuvchilar boshqaruvi | ✅ | — | — | — | — | — |
| E'lonlar, kurslar, hisobotlar, yil almashuvi | ✅ | — | — | — | — | — |
| O‘z guruhi, jadvali, to‘lov va qarzlari | — | — | ✅ | ✅ (farzand) | — | — |
| Ma'lumotlarim (profil) | ✅ | — | ✅ | ✅ | — | — |
| Til (Lotin / Kirill) | ✅ | — | ✅ | ✅ | ✅ | ✅ |
| Ovozli va matnli AI | ✅ (to‘liq) | ✅ (4 bo‘lim) | ✅ (cheklangan) | ✅ (cheklangan) | — | — |
| Xabarlar nusxasini olish | — | — | — | — | ✅ | — |
| Kurslar, manzil, kursga yozilish | — | — | — | — | — | ✅ |

### 👑 Admin

Pastda doimiy **4 ta tugma**: `📋 Bugun` · `💳 To'lovlar` · `📚 O'quv` · `⚙️ Boshqaruv`. Har biri bitta kartani
ochadi; qolgan hammasi shu kartaning ichida almashadi (`⚙️ Boshqaruv › 📢 E'lonlar`, `⬅️ Orqaga`):

| Tugma | Ichida |
|---|---|
| 📋 Bugun | bugungi guruhlar → 1 bosishda yo‘qlama, `🧾 Cheklar (N)`, `🆕 So'rovlar (N)`, `💸 Qarzdorlar (N)` |
| 💳 To'lovlar | kutilayotgan cheklar, qarzdorlar (guruhma-guruh), to‘lov kiritish, to‘lovlar tarixi |
| 📚 O'quv | yo‘qlama, talabalar (`Faol` / `⏳ Zaxira`), guruhlar & kurslar, ustozlar, uyga vazifa |
| ⚙️ Boshqaruv | e'lonlar (erkin / chek haqida), odamlar & ruxsatlar (foydalanuvchilar, adminlar, kuzatuvchilar, bloklaganlar), hisobotlar, sozlamalar (til, ma'lumotlarim, rolni almashtirish, yil almashuvi) |

- **🔎 Menyusiz qidiruv:** hech qanday forma ochiq bo‘lmaganda talaba ismi, telefon raqamining bir qismi, guruh nomi
  yoki `qarz`, `yo'qlama`, `yo'qlama Kids` kabi so‘z yozilsa (yoki ovozda aytilsa), darhol amallar kartasi chiqadi.
- **↩️ Bekor qilish:** qo‘lda kiritilgan to‘lov, yo‘qlama va Faol ↔ Zaxira o‘tkazishdan keyin 30 soniya ichida
  bitta tugma bilan aynan oldingi holat qaytadi. Karta egasi tasdiqlagan cheklar va e'lonlarda bu tugma yo‘q.
- **📋 Dars oxiri eslatmasi:** dars tugashiga 15 daqiqa qolganda Ustozga bitta qatorli eslatma (darsga bir marta;
  yo‘qlama belgilangan bo‘lsa yuborilmaydi).
- **📄 Qarzdorlar PDF:** qarzdorlar ro‘yxati ostidagi `📄 PDF yuklab olish` (bitta guruhda `📄 Shu guruh PDF`).
  Matn yoki ovoz bilan ham: `qarzdorlar ro'yxati`, `qarzdorlarni PDF qilib ber`,
  `Kids mishkat qarzdorlarini PDF qilib ber`, `список должников`. Faqat Adminlar.
- **Boshlanish sanasi:** Talabani tahrirlash → `📅 Boshlanish sanasini o‘zgartirish` yoki `🔄 Sikl boshidan hisoblash`;
  joriy sikl summasi qayta hisoblanadi (`eski summa → yangi summa`).
- **Guruh o‘zgarishlari:** darhol saqlanadi, lekin guruhga yuborilmaydi; `📢 Guruhga yuborish (N)` hammasini bitta
  xabarda yuboradi, `🔕 Xabarsiz yakunlash` hech narsa yubormaydi.
- **Yo‘qlama:** istalgan guruh va sana uchun; juft (kuniga 2 ta) darslar; "🚫 Bugungi dars bo‘lmaydi"
  (dars bekor qilinadi, sikl oxiriga o‘rnini bosuvchi dars qo‘shiladi); "➕ Qo‘shimcha dars".
- **Talabalar & Zaxira:** qo‘shish (`oy boshidan` yoki `bugundan` hisoblash), tahrirlash, boshqa
  guruhga o‘tkazish (eski guruhda qoldirish imkoni bilan), `Zahira guruhi`ga o‘tkazish va qaytarish,
  o‘chirish, qurilmani (Telegram akkauntni) ulash havolasi, ota-onalarni guruh bo‘yicha taklif qilish,
  eski (tizimdan oldingi) qarzlarni kiritish.
- **Guruhlar:** yaratish (taqvim orqali boshlanish sanasi, dars kunlari, vaqti yoki "Kelishilgan vaqtda",
  oylik to‘lov, darslar soni), tahrirlash (nom, ustoz, kunlar, vaqt, narx, darslar soni, Telegram
  guruh chat ID), ❄️ muzlatish / qayta faollashtirish, o‘chirish, guruh chatini `/link_group` bilan bog‘lash.
- **To‘lovlar va qarzlar:** to‘liq va qisman to‘lov, qisman to‘lovni tahrirlash, bekor qilish,
  qarzdorlar ro‘yxati (qisqacha / batafsil, nusxalanadigan dars sanalari bilan), bitta talabaga yoki
  hammaga qarz eslatmasi.
- **🧪 Demo rejim (faqat Admin):** "Rolni almashtirish" → Talaba / Ota-ona tanlanganda Adminning hisobi birorta
  talabaga ulanmagan bo‘lsa, bot faqat xotiradagi namunaviy ma’lumotlarni ko‘rsatadi (bazaga, Google Sheets’ga va
  «Cheklar»ga hech narsa yozilmaydi). Chiqish: `/admin` yoki "🔙 Adminga qaytish".
- **🔔 Bitta chatga bitta qarz eslatmasi:** o‘zi ham o‘qiydigan ota-ona yoki bog‘langan yaqin kishiga barcha
  qarzlar bitta xabarda, umumiy jami bilan boradi (haftalik, "Eslatma yuborish", AI va Mini App). Eslatmada
  faqat oy nomlari va sanalar ko‘rsatiladi. "📄 Batafsil" / "🔼 Qisqacha" tugmasi xabarning o‘zini o‘zgartiradi;
  uni oluvchi, Admin va 👁 Kuzatuvchi bosa oladi (Kuzatuvchi nusxasida ham tugma bor).
- **💳 Guruhga oylik to‘lov eslatmasi** guruhning oylik to‘lov summasini ko‘rsatadi; summa bo‘sh yoki 0 bo‘lsa,
  qator chiqmaydi va Adminga ogohlantirish boradi.
- **👥 Guruhlarim (Ustoz):** har bir guruh uchun alohida tugma. Bosilganda shu xabarning o‘zida faqat o‘sha
  guruhning faol talabalari (telefon, Telegram, ota-ona kontaktlari) ko‘rinadi; uzun ro‘yxat sahifalanadi.
  Boshqa ustozning guruhi ochilmaydi; qarz va admin tugmalari ko‘rsatilmaydi.
- **➕ Talaba qo‘shish (Ustoz):** `👥 Guruhlarim` ichida (barcha o‘z guruhlari) va bitta guruh kartasida
  (shu guruhga). Taklif havolalari va telefoni yo‘q farzandlarni ota-ona orqali qo‘shish Admindagi bilan bir xil;
  faqat o‘ziga biriktirilgan guruhlar. Qarindosh biriktirish va eski qarz — faqat Admin.
- **🆕 Qo‘shilish so‘rovlari:** `ADMIN_IDS` va faqat shu guruhning ustoziga boradi. Birinchi bosgan hal qiladi;
  qolgan nusxalarda tugmalar olib tashlanib, kim hal qilgani yoziladi.
- **📎 Chek biriktirish:** to‘lovni tasdiqlashning har bir qadamida; chek rasmi yoki
  PDF to‘g‘ridan-to‘g‘ri botga ham yuboriladi:
  hisobga ulangan har bir kishi (o‘zi, farzandlari, 🔗 Ota–Bola qarindoshlari) hisobga olinadi, ochiq rol muhim emas:
  - avval fayl tekshiriladi (rasm; PDF — matni va 1-sahifa rasmi birga). Bank to‘lov cheki bo‘lmasa (do‘kon cheki,
    odamlar, bino, uy vazifasi, boshqa PDF) shu yerda to‘xtaydi: summa so‘ralmaydi, hech narsa saqlanmaydi va
    yuborilmaydi;
  - 🔐 AI faqat o‘qiydi, qarorni bot qiladi. Quyidagilar rad etiladi: muvaffaqiyatsiz yoki kutilayotgan to‘lov;
    so‘m bo‘lmagan valyuta; boshqa kartaga (`PAYMENT_CARD_NUMBER` oxirgi 4 raqami) yoki boshqa qabul qiluvchiga
    (`PAYMENT_CARD_OWNER`; Lotin/Kirill, bosh harflar va yashirilgan ismlar tushuniladi) o‘tkazilgan to‘lov; qabul
    qiluvchisi ko‘rinmaydigan chek; `MAX_RECEIPT_AGE_DAYS` (standart 45) kundan eski chek. Karta va ism `.env`da
    bo‘lmasa, qabul qiluvchi tekshirilmaydi. Ism bankda qanday chiqsa, `.env`da shunday yozilishi kerak;
  - Xira chekda qayta rasm
    so‘raladi; ikkinchisi ham xira bo‘lsa (va qabul qiluvchi tasdiqlansa), summa qo‘lda yoziladi va karta egasiga
    "⚠️ Chek xira" belgisi bilan boradi.
    AI ishlamasa (yoki GEMINI_API_KEY bo‘lmasa) chek qabul qilinmaydi, birozdan keyin qayta yuborish so‘raladi; xatolik
    takrorlansa, Adminlarga lichkada xabar boradi. Ketma-ket 3 ta chek bo‘lmagan fayl — 5 daqiqalik tanaffus;
  - summa chekdan avtomatik o‘qiladi. Chek haqiqiy, lekin summa o‘qilmasa, bir marta so‘raladi. Qo‘lda yozilgan summa
    5 000 000 so‘mdan (yoki 3 oylik to‘lovdan, qaysi biri katta bo‘lsa) oshsa, qabul qilinmaydi;
  - oylar hech qachon so‘ralmaydi: eng eski qarzdan boshlab (FIFO), qarz bo‘lmasa joriy oy / avans;
  - faqat 1 kishi — chek darhol karta egasiga ketadi;
  - 2+ kishi — summa barcha qarzni yoki har birining eng eski 1 oyini qoplasa, so‘ralmasdan taqsimlanadi;
    yetmasa — "Kim uchun to‘lov qilyapsiz?": o‘zi, har bir qarindosh yoki "Barchasi uchun" (bitta umumiy chek);
  - Admin / Ustoz / Kuzatuvchi — yuqoridagi tugmalar + "🏫 Boshqa talaba uchun"; hech kim ulanmagan bo‘lsa, darhol guruh → talaba;
  - ulanmagan hisob — chek qabul qilinmaydi.
  Karta egasi kartasida yopiladigan oylar va qoladigan qarz ko‘rinadi; tasdiqlangach yuborgan kishiga
  yopilgan oylar va aniq qolgan qarz yoziladi.
  Takroriy chek (to‘lov kodi, fayl yoki talaba + summa + sana bir xil) tekshirilayotgan yoki tasdiqlangan bo‘lsa, qabul
  qilinmaydi. Rad etilgan chekni qayta yuborish mumkin: "♻️ Qayta yuborilgan (avval rad etilgan)" belgisi bilan boradi.
  "✅ Pul tushdi" — chekning o‘zi tahrirlanadi; "❌ Pul tushmadi" — chek «Cheklar» bo‘limidan o‘chiriladi (bazada qoladi),
  Adminlar va chek yuborgan kishiga lichkada xabar boradi. Guruhga alohida xabar yozilmaydi. Eski (48 soatdan oshgan)
  cheklarni ham o‘chirish uchun botga guruhda «Xabarlarni o‘chirish» huquqini bering.
  Chek «Cheklar» bo‘limiga yuborilmasa, Adminga aniq sabab va "🔄 Qayta yuborish" tugmasi keladi.
- **Eslatmalar:** shaxsiy to‘lov va qarz eslatmalarida chek haqida qisqa izoh va "📎 Chek yuborish" tugmasi bor;
  tugma faylni qanday biriktirishni tushuntiradi.
- **📎 Chek haqida e'lon** (⚙️ Boshqaruv → E'lonlar): faol talaba va ota-onalarga bir martadan e'lon. Avval namuna va
  qabul qiluvchilar soni ko‘rsatiladi; "✅ Ha, yuborish" bosilmaguncha hech narsa yuborilmaydi.
- **🚫 Bloklaganlar** (⚙️ Boshqaruv → Odamlar & Ruxsatlar): botni bloklagan yoki topilmagan foydalanuvchilar (ism, rol, farzand,
  telefon, @username, ID, sabab, sana). E’lon va eslatmalardan keyin yetmaganlar ham shu tafsilotlar bilan chiqadi.
  Foydalanuvchi botga yana yozsa, ro‘yxatdan o‘zi chiqadi.
- **`/test_check_log`:** «Cheklar» bo‘limiga sinov xabari yuboradi va natijani ko‘rsatadi (faqat admin).
  Shu buyruq bo‘limning o‘zida yozilsa, uning chat ID va topic ID raqamlari ham chiqadi.
- **Ustozlar / Adminlar:** taklif havolasi, guruhga biriktirish, o‘chirish; dinamik adminlar.
- **E'lonlar:** umumiy e'lon yoki bayram (dars bo‘lmaydi, jadval surilishi bilan) — bitta yoki barcha guruhlarga.
- **Lidlar va kurslar:** mehmonlar arizalari (`Qiziquvchilar_Lidlar`), kurslar va narxlar ro‘yxati.
- **Hisobotlar:** "📊 Bugungi hisobot" (darslar, yo‘qlama, talabalar, kassa), yillik HTML arxiv hisobot.
- **Yil almashuvi:** `{Guruh}_{Yil}` varaqlarini yangi yil uchun yaratish (1-yanvar avtomatik + qo‘lda tugma).
- **`/test_escalation`:** 3 bosqichli yo‘qlama eskalatsiyasining jonli diagnostikasi (faqat admin).
- **Kuzatuvchilar:** taklif havolasi, ID bo‘yicha tayinlash, o‘chirish.
- **Rolni almashtirish:** adminlar va bir nechta rolli foydalanuvchilar uchun Sozlamalar / Profil / Guruhlarim ichida.

### 👨‍🏫 Ustoz

Pastda **aniq 3 ta tugma**: `📋 Yo'qlama` · `📚 Vazifa` (uyga vazifa, dars mavzusi) ·
`👥 Guruhlarim` (o‘z guruhlari va to‘lovni tasdiqlash).

- Ustoz faqat **o‘ziga biriktirilgan guruhlar** bilan ishlaydi.
- Yo‘qlama oqimi ichida "🚫 Bugungi dars bo‘lmaydi" va "➕ Qo‘shimcha dars" tugmalari mavjud.
- `TeacherScopeMiddleware` (`app/teacher_scope.py`) olib tashlangan bo‘limlarni (Oylik, Jadval,
  talaba qo‘shish/tahrirlash, Ma'lumotlarim, Til, qarz eslatmalari va h.k.) qo‘lda
  yozilgan matn, eski klaviatura yoki eski inline tugmalar orqali ochishni ham bloklaydi.
  Adminlar (Ustoz rejimiga o‘tgan asosiy admin ham) hech qachon cheklanmaydi.
- AI yordamchi ham Ustoz uchun faqat shu bo‘limlardagi asboblar bilan ishlaydi (`TEACHER_TOOLS`).

### 🎓 Talaba

Pastda 3 ta tugma: `💳 To'lov & Chek` · `📊 Davomat & Dars` (jadval va guruh ham shu yerda) ·
`👤 Profil` (ma'lumotlar, til, ikki rolli foydalanuvchida `🔄 Rolni almashtirish`).

- Guruh, ustoz va guruhdoshlar; dars kunlari va vaqti; to‘langan oylar va qarzlar.
- Har bir darsdan keyin "🟢 qatnashdingiz / 🔴 qatnashmadingiz", mavzu va uyga vazifa xabarlari.
- AI orqali: bo‘limlarni ochish, profilni tahrirlash, kurslar/manzil ma'lumoti, tilni almashtirish.

### 👨‍👩‍👧 Ota-ona

Talaba bilan bir xil 3 ta tugma: `💳 To'lov & Chek` · `📊 Davomat & Dars` · `👤 Profil`.

- Har bir farzand bo‘yicha jadval, to‘lovlar, qarzlar va to‘lanmagan dars sanalari.
- Davomat, dars mavzusi, uyga vazifa, yangi oy to‘lovi va haftalik qarz eslatmalari avtomatik keladi.
- AI orqali: kurslar va markaz ma'lumoti (narx, manzil, telefon), profil, til, rol almashtirish.

### 👁 Kuzatuvchi

- Faqat o‘qish uchun audit roli. Pastda 2 ta tugma: `📊 Bugun` (holat va til ham shu yerda) · `📈 Hisobotlar`.
- Bot **Ustoz, Talaba va Ota-ona**ga yuborgan har bir shaxsiy xabarning nusxasini avtomatik oladi
  (`ObserverMirrorRequestMiddleware` → `app/services/observers.py`).
- **Admin** shaxsiy xabarlari va **Telegram guruh chatlari** nusxalanmaydi. Kuzatuvchida yozish
  amallari va AI yo‘q (`ObserverReadOnlyMiddleware`).

### 👤 Mehmon (Guest)

- Menyu: `📚 Kurslarimiz` · `✍️ Kursga yozilish` · `📍 Manzil va aloqa` · `🌐 Til`.
- Ariza `Qiziquvchilar_Lidlar` varag‘iga yoziladi va adminlarga yuboriladi.
- Guruh havolasi (`join_…`) orqali guruhga qo‘shilish so‘rovi; ota-onaning guruhga qo‘shilish so‘rovi (`pjoin_…`).

### Taklif havolalari (deep-link)

| Prefiks | Maqsad |
|---|---|
| `adm_…` | Admin taklifi |
| `tch_…` | Ustoz taklifi |
| `join_…` | Guruhga qo‘shilish so‘rovi (admin/ustoz tasdiqlaydi) |
| `stu_…` | Talaba akkauntini (qurilmani) ulash |
| `par_…` / `parent_…` | Ota-onani farzandiga ulash |
| `parbatch_…` | Guruh ota-onalarini ommaviy taklif qilish |
| `pjoin_…` | Ota-onaning guruhga qo‘shilish arizasi |
| `obs_…` | Kuzatuvchi taklifi |

---

## 3. Asosiy funksional modullar

### 3.1. 3 bosqichli avtomatik yo‘qlama eskalatsiyasi (`app/scheduler.py`)

`process_attendance_escalations` har daqiqada ishlaydi. Vaqt dars **tugashidan** hisoblanadi
(dars tugashi = `Dars_Vaqti` boshlanishi + `LESSON_DURATION_MINUTES`, standart 90 daqiqa, yoki
oraliqdagi tugash vaqti, masalan `14:00 - 15:30`).

| Bosqich | Vaqt | Natija |
|---|---|---|
| 1 | dars tugagach **+90 daqiqa** | Ustozga 1-eslatma va "📋 Yo‘qlama qilish" tugmasi |
| 2 | **+120 daqiqa** | Ustozga 2-eslatma |
| 3 | **+150 daqiqa** | **Avtomatik yo‘qlama**: barcha faol talabalar ✅ Keldi deb belgilanadi |

3-bosqichda:
- Yo‘qlama Sheets va SQLite'ga oddiy yo‘qlama kabi yoziladi, guruh chatiga "📋 Dars yakunlandi"
  xulosasi (haqiqiy ustoz nomi bilan) yuboriladi.
- Talaba va ota-onalarga **neytral** oy holati xabari boradi: `X / Y-dars o‘tildi`
  ("keldi / kelmadi" deb yozilmaydi). Har bir chatga bitta xabar.
- Ustozga vaqt tugagani, adminlarga "🤖 Avtomatik yo‘qlama bajarildi" xabari.

Boshqa xususiyatlar:
- **`DD.MM` ustunlari** (`09.12`) sikl varag‘idan aniqlanadi; sarlavhalar normallashtiriladi (oy nomi bilan yozilgan sanalar ham).
- **Hash qo‘shimchali varaqlar:** uzun yoki maxsus belgili guruh nomlari uchun `~xxxx_2026` kabi
  varaq nomlari to‘g‘ri topiladi (`normalize_sheet_base`, `match_group_sheet_title`).
- **Juft darslar** (`Kunlik_Dars_Soni = 2`) har bir sessiya alohida kuzatiladi; "Kelishilgan vaqtda"
  guruhlari eskalatsiyadan chiqariladi (ustozga alohida eslatma boradi).
- **Ishga tushishdagi catch-up:** birinchi tekshiruv startdan 10 soniya keyin; 6 soatdan ortiq
  kechikkan bosqich o‘tkazib yuboriladi (`ESCALATION_GRACE`).
- **`Dars_Vaqti` resync:** guruh vaqti/kunlari o‘zgarsa, kutilayotgan eskalatsiyalar yangi vaqtga moslanadi.
- **`/test_escalation`:** bugungi darslar, tugash vaqti, joriy bosqich va keyingi bosqich vaqtini ko‘rsatadi.

### 3.2. Rejalashtirilgan ishlar (APScheduler, `Asia/Tashkent`)

| Ish | Davriylik | Vazifasi |
|---|---|---|
| `process_lesson_reminders` | har 2 daqiqa | Dars oldi eslatmalari |
| `process_initial_group_notices` | har 1 daqiqa | Yangi guruh uchun boshlang‘ich xabarlar |
| `process_attendance_escalations` | har 1 daqiqa | 3 bosqichli eskalatsiya |
| `auto_publish_pending_topics` | har 2 daqiqa | Saqlangan dars mavzularini avtomatik e'lon qilish |
| `process_completed_cycles` | har 5 daqiqa | Tugagan sikl xulosasi (ota-ona / talaba) |
| `teacher_topic_reminder` | har kuni 18:00 | Mavzu kiritilmagan darslar haqida ustozga eslatma |
| `weekly_debt_reminder` | dushanba 10:00 | Haftalik qarz eslatmasi |
| `year_end_rollover` | 1-yanvar 00:05 | Yangi yil varaqlari (+ startup tekshiruvi) |

### 3.3. Sikl asosidagi to‘lov va qarz tizimi

- **Standart to‘lov:** narxi kiritilmagan har bir guruhga avtomatik **425,000 so'm** beriladi
  (startup'da jim — hech kimga xabar yuborilmaydi; yangi guruhlar uchun ham).
- **Yangi oy (sikl) qarzi faqat 1-darsdan keyin:** yangi sikl varag‘i yaratilganda qarz yozilmaydi.
  Siklning **birinchi darsi yo‘qlamasi** saqlangandagina (`app/services/cycle_fee.py`) har bir faol
  talabaga qarz qo‘shiladi, `Qarzdor_Oylar` yangilanadi va talaba/ota-onaga bitta xabar yuboriladi.
  Bu bir marta bajariladi (SQLite `cycle_fee_cycles` / `cycle_fee_charges`); 1-dars bekor qilinsa,
  birinchi haqiqiy belgilangan dars hisoblanadi. To‘lagan yoki faol bo‘lmagan talabalar o‘tkazib yuboriladi.
- **To‘liq va qisman to‘lovlar:** to‘langan / qolgan summa ko‘rsatiladi; qisman to‘lovni tahrirlash va bekor qilish.
- **Eski (legacy) qarzlar:** tizimdan oldingi qarzlar alohida jadvalda, to‘landi deb belgilash mumkin.
- **Aqlli summa kiritish (`app/services/money_input.py`):**
  - `300000`, `250 000`, `1,500,000`, `300k`, `300 ming`, `1.5 mln` → aniq summa;
  - qisqa son (`300`, `45`) → "Oxiriga 000 qo‘shilsinmi?" `[✅ Ha, 300,000 so'm] [🔹 Yo‘q, 300 so'm]`;
  - yagona format: `500,000 so'm` / `500,000 сўм`; Sheets'da `#,##0" so'm"`.
- **Qarz eslatmalari:** to‘lov kartasi (`PAYMENT_CARD_NUMBER`, `PAYMENT_CARD_OWNER`) bilan,
  to‘lanmagan dars sanalari ro‘yxati bilan.

### 3.4. Ovozli va matnli AI agent (`app/ai_assistant.py`, `app/handlers/ai.py`)

- **To‘g‘ridan-to‘g‘ri audio:** ovozli xabar, audio fayl va dumaloq video (video note) Gemini'ga
  bevosita yuboriladi (alohida transkripsiyasiz). Cheklovlar: 35 soniyagacha, 15 MB.
- **FSM'dan avtomatik chiqish:** ovozli buyruq yarim qolgan formani yopadi va bajariladi.
- **Asosiy va zaxira model:** `GEMINI_PRIMARY_MODEL` 429/503/404 qaytarsa, so‘rov darhol
  `GEMINI_FALLBACK_MODEL`da takrorlanadi; jim qayta urinish navbati va "o‘ylayapman" pufakchasi.
- **Xavfsiz yozish:** har bir yozish amali avval **qoralama karta** (✅ Tasdiqlash / ❌ Bekor qilish),
  10 daqiqa amal qiladi. Bir nechta karta bo‘lsa — `✅ Hammasini tasdiqlash`. "Ha", "Tasdiq", "Bekor"
  so‘zlari bilan ovozda ham tasdiqlash mumkin.
- **Aqlli standart qiymatlar:** guruh aytilmasa, ustozning yagona yoki joriy dars guruhi tanlanadi;
  Lotin/Kirill aralash ismlar uchun noaniq (fuzzy) moslashtirish.
- **Rol bo‘yicha qulflash** server tomonida (`dispatch_tool`): Admin — to‘liq; Ustoz — faqat 4 bo‘lim;
  Talaba/Ota-ona — o‘z bo‘limlari, profil, til, kurslar; Kuzatuvchi va Mehmon — AI yo‘q.
- **Qisqa xotira:** oxirgi 4 ta muloqot, 10 daqiqa; tuzilgan xotira (oxirgi guruh/talaba).

Rollar bo‘yicha 1–4 so‘zli buyruqlar namunasi:

| Rol | Misollar |
|---|---|
| Admin | "Bugungi hisobot", "Qarzdorlar", "Alini zaxiraga o‘tkaz", "Kids 2 ni muzlat", "Kuzatuvchi havolasi" |
| Ustoz | "Hamma keldi", "Ali kelmadi", "Bugun dars yo‘q", "Mavzu: Loops", "Uyga vazifa: 12-mashq", "Ali to‘ladi" |
| Talaba | "Jadvalim", "Qarzlarim", "Kirillchaga o‘t" |
| Ota-ona | "Farzandim jadvali", "To‘lovlar", "Manzil qayerda?" |

To‘liq qo‘llanma: [`docs/AI_VOICE_GUIDE_UZ.md`](docs/AI_VOICE_GUIDE_UZ.md).

### 3.5. Talabalar, guruhlar va Zaxira boshqaruvi

- **Qabul:** talabani `oy boshidan` (to‘liq sikl) yoki `bugundan` (faqat qolgan darslar) hisoblab qo‘shish.
- **Qurilmani ulash:** talaba/ota-ona Telegram akkauntini `stu_…` / `par_…` havolasi orqali bog‘lash.
- **Guruhga o‘tkazish:** eski guruhda qoldirib yoki olib tashlab.
- **Zaxira:** `Zahira guruhi` — vaqtincha to‘xtagan talabalar; oldingi guruh va izoh saqlanadi, qaytarish mumkin.
- **Muzlatish (❄️ Muzlatish):** `Guruhlar.Holat = Muzlatilgan`, `Muzlatilgan_Sana`; muzlatilgan guruhda
  eslatmalar va eskalatsiya ishlamaydi. Holat ishga tushishda SQLite bilan sinxronlanadi.
- **Jadvalni o‘zgartirish:** `Dars_Vaqti` / `Dars_Kunlari` o‘zgarganda taqvim saqlanadi va eskalatsiyalar qayta hisoblanadi.
- **Sikl almashuvi:** sikl tugagach yangi sikl varag‘i avtomatik yaratiladi; ota-ona/talabaga xulosa boradi.

### 3.6. Bildirishnomalar va guruh chati

- Yo‘qlamadan keyin guruh chatiga xulosa, talaba va ota-onalarga shaxsiy xabar (ota va ona alohida).
- Dars mavzusi va uyga vazifa guruhga va oilalarga yuboriladi.
- `📄 Batafsil / 📋 Qisqacha` bilan xabarlarni ochib-yopish.
- Telegram guruhi supergroup'ga o‘tsa, yangi chat ID avtomatik saqlanadi.

---

## 4. Loyiha tuzilishi

```text
mishkat_bot/
├── main.py                  # Kirish nuqtasi: DB, Sheets, middleware, routerlar, scheduler, polling
├── backup.py                # SQLite zaxira nusxasi + hisobotni Telegram'ga yuborish (cron uchun)
├── requirements.txt         # Ishlab chiqarish kutubxonalari
├── requirements-dev.txt     # pytest
├── pytest.ini
├── docs/
│   ├── AI_VOICE_GUIDE_UZ.md           # AI yordamchi bo‘yicha foydalanuvchi qo‘llanmasi
│   └── NON_ADMIN_MESSAGE_TEMPLATES.md # Ustoz/Talaba/Ota-ona xabar shablonlari
├── app/
│   ├── config.py            # .env o‘qish, ADMIN_IDS, Gemini, markaz ma'lumotlari, 425,000 standart narx
│   ├── database.py          # SQLite sxemasi va barcha so‘rovlar (aiosqlite)
│   ├── sheets.py            # SheetsManager: Google Sheets bilan barcha ish (talabalar, guruhlar, sikllar)
│   ├── scheduler.py         # APScheduler ishlari, eskalatsiya, yil almashuvi, watchdog
│   ├── ai_assistant.py      # Gemini dvigateli, asboblar (TOOLS), qoralamalar, rol qulfi
│   ├── keyboards.py         # Barcha Reply/Inline klaviaturalar
│   ├── locales.py           # Lotin/Kirill matnlar, t(), button_texts()
│   ├── middlewares.py       # FSM qulfi, ikki marta bosish, kuzatuvchi, ustoz doirasi, xavfsiz yuborish
│   ├── teacher_scope.py     # Ustozning 4 tugmali doirasi (bloklanadigan tugma/callback/holatlar)
│   ├── states.py            # FSM holatlari
│   ├── announcements.py     # E'lon / bayram / uyga vazifa logikasi
│   ├── debt_view.py         # Qarzlarni ko‘rsatish va summa formatlash
│   ├── notify_dedupe.py     # Takroriy bildirishnomalarning oldini olish
│   ├── errors.py            # Global xato ishlovchisi (foydalanuvchiga do‘stona javob)
│   ├── utils.py             # Vaqt (Toshkent), sana formatlari, arxiv hisobot yuborish
│   ├── handlers/
│   │   ├── start.py         # /start, rollar, deep-link, ro‘yxatdan o‘tish, profil, til, rol almashtirish
│   │   ├── attendance.py    # Yo‘qlama, dars bekor qilish, qo‘shimcha dars, /test_escalation
│   │   ├── schedule.py      # Dars jadvali, dars mavzulari
│   │   ├── payments.py      # To‘lovni tasdiqlash, qisman to‘lov, qarzdorlar, eslatmalar
│   │   ├── students.py      # Talabalar, Zaxira, ota-onalar, eski qarzlar
│   │   ├── groups_info.py   # Guruhlar, ustozlar/adminlar boshqaruvi, muzlatish
│   │   ├── announcements.py # E'lon va uyga vazifa menyusi
│   │   ├── hubs.py          # Pastki tugmalar, ichki kartalar, 📋 Bugun, menyusiz qidiruv
│   │   ├── student_start.py # Talabaning boshlanish sanasi
│   │   ├── menus.py         # Hisobotlar, yil almashuvi, eski menyu tugmalari
│   │   ├── money.py         # "Oxiriga 000 qo‘shilsinmi?" javoblari
│   │   ├── guest.py         # Mehmon: kurslar, ariza, manzil
│   │   ├── parent_join.py   # Ota-onaning guruhga qo‘shilish arizalari
│   │   ├── observers.py     # Kuzatuvchi holati va admin paneli
│   │   └── ai.py            # Ovoz/matn → AI, qoralama kartalari (eng oxirgi router)
│   └── services/
│       ├── cycle_fee.py         # Yangi sikl qarzini 1-darsdan keyin yozish
│       ├── money_input.py       # Aqlli summa kiritish va formatlash
│       ├── group_freeze.py      # Guruhni muzlatish va holat sinxroni
│       ├── observers.py         # Kuzatuvchilarga xabar nusxalash
│       ├── ai_extra_actions.py  # AI uchun qo‘shimcha amallar (tugmalar bilan bir xil kod)
│       └── uz_script.py         # Lotin ↔ Kirill transliteratsiya
└── tests/                   # pytest (Telegram, Sheets va Gemini'siz, xotiradagi soxta varaqlar bilan)
    ├── conftest.py                                   # FakeWS / FakeSS, make_manager, vaqtinchalik DB
    ├── test_full_escalation_system.py                # 3 bosqichli eskalatsiya
    ├── test_cycle_first_lesson_debt_and_auto_att_msg.py
    ├── test_teacher_four_buttons_only.py             # Ustozning 3 tugmasi
    ├── test_observer_role.py                         # Kuzatuvchi roli
    ├── test_payments_debts.py, test_v9_money.py      # To‘lov va summalar
    ├── test_mishkat_voice_ai_*.py, test_ai_matching.py
    └── ...                                           # jadval, yil almashuvi, imzo, bildirishnomalar
```

**Router tartibi (`main.py`):** `ai_media` (ovoz birinchi) → `hubs` → `start` → `observers` → `money` →
`menus` → `parent_join` → `guest` → `schedule` → `students` → `attendance` → `payments` →
`announcements` → `groups_info` → `quick_search` → `ai` (oxirgi: faqat hech kim ishlamagan matn AI'ga boradi).

---

## 5. Sozlash va serverga o‘rnatish

### 5.1. Talablar

- Linux server (systemd bilan), **Python 3.10+**
- Telegram bot tokeni ([@BotFather](https://t.me/BotFather))
- Google Cloud loyihasi: **Google Sheets API** va **Google Drive API** yoqilgan, Service Account
- (ixtiyoriy) Google Gemini API kaliti — bo‘lmasa AI o‘chiq, qolgan hamma narsa ishlaydi

### 5.2. O‘rnatish

```bash
git clone https://github.com/MrSancho05/mishkat_bot.git
```

```bash
cd mishkat_bot
```

```bash
python3 -m venv venv
```

```bash
source venv/bin/activate
```

```bash
pip install -r requirements.txt
```

### 5.3. Google Service Account

1. Google Cloud Console → *IAM & Admin → Service Accounts* → yangi akkaunt → **JSON kalit** yuklab oling.
2. Faylni loyiha ildiziga `credentials.json` nomi bilan qo‘ying (yoki `CREDENTIALS_PATH`da yo‘lni ko‘rsating).
3. Google Sheets jadvalini service account email manziliga (`...@...iam.gserviceaccount.com`) **Muharrir** huquqi bilan ulashing.
4. Jadval ID'sini URL'dan oling: `https://docs.google.com/spreadsheets/d/<SPREADSHEET_ID>/edit`.

Kerakli varaqlar (`Baza_Talabalar`, `Guruhlar`, `Ustozlar`, `Audit_Log`, `Qiziquvchilar_Lidlar`)
bot ishga tushganda `ensure_master_sheets` orqali tekshiriladi va yetishmasa yaratiladi.

### 5.4. `.env` fayli

Loyiha ildizida `.env` yarating (faqat namuna qiymatlar — haqiqiy tokenlarni hech qachon repoga qo‘shmang):

```dotenv
# --- Telegram ---
BOT_TOKEN=123456789:YOUR_BOT_TOKEN_HERE
ADMIN_IDS=111111111,222222222        # vergul bilan ajratilgan adminlar
ADMIN_ID=111111111                   # asosiy admin (rolni almashtirish); bo'lmasa ADMIN_IDS[0]

# --- Google Sheets ---
SPREADSHEET_ID=your_spreadsheet_id_here
CREDENTIALS_PATH=credentials.json
DB_PATH=data/bot.db

# --- Google Gemini AI (ixtiyoriy) ---
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_PRIMARY_MODEL=gemini-3.5-flash
GEMINI_FALLBACK_MODEL=gemini-3.5-flash-lite

# --- To'lov kartasi (qarz eslatmalarida) ---
PAYMENT_CARD_NUMBER=8600 0000 0000 0000
PAYMENT_CARD_OWNER=Ism Familiya

# --- 🧾 To'lov cheklari (admin guruhidagi "Cheklar" bo'limi, ixtiyoriy) ---
PAYMENT_LOG_CHAT_ID=-1001234567890   # admin guruh ID
PAYMENT_LOG_THREAD_ID=123            # "Cheklar" topic ID
CARD_OWNER_ID=333333333              # "✅ Pul tushdi" bosadigan karta egasi
CARD_OWNER_NAME=Karta egasi
PAYMENT_LOG_AUTO_SEND=true
MAX_RECEIPT_AGE_DAYS=45              # bundan eski chek qabul qilinmaydi (0 = cheklovsiz)

# --- Dars davomiyligi (eskalatsiya hisobi uchun, daqiqa) ---
LESSON_DURATION_MINUTES=90

# --- Yillik arxiv hisobot yuboriladigan chat ---
BACKUP_CHAT_ID=-1001234567890
BACKUP_THREAD_ID=

# --- Markaz ma'lumotlari (Mehmon menyusi "📍 Manzil va aloqa") ---
CENTER_NAME=Mishkat NTM
CENTER_ADDRESS=Shahar, ko'cha, uy
CENTER_LANDMARK=Mo'ljal
CENTER_PHONE=+998 90 000 00 00
CENTER_PHONE_2=
CENTER_TELEGRAM=@your_channel
CENTER_INSTAGRAM=your_instagram
CENTER_WORKING_HOURS=09:00-18:00
CENTER_MAP_URL=https://maps.example.com/your-location
CENTER_LATITUDE=41.0000
CENTER_LONGITUDE=69.0000
```

| O‘zgaruvchi | Majburiy | Izoh |
|---|:-:|---|
| `BOT_TOKEN` | ✅ | Yo‘q bo‘lsa bot ishga tushmaydi |
| `SPREADSHEET_ID` | ✅ | Google Sheets jadvali |
| `ADMIN_IDS` | ✅ | Adminlar Telegram ID'lari |
| `ADMIN_ID` | — | Asosiy admin |
| `CREDENTIALS_PATH` | — | Standart: `credentials.json` |
| `DB_PATH` | — | Standart: `data/bot.db` |
| `GEMINI_API_KEY` | — | Bo‘sh bo‘lsa AI o‘chiq |
| `GEMINI_PRIMARY_MODEL` / `GEMINI_MODEL` | — | Asosiy model |
| `GEMINI_FALLBACK_MODEL` | — | Zaxira model |
| `GEMINI_TEXT_MODEL` | — | Yozma so‘rovlar uchun yengil, tez model (standart: zaxira model). Ovoz va cheklar doim asosiy modelda |
| `PAYMENT_CARD_NUMBER` / `CARD_NUMBER` | — | Bo‘sh bo‘lsa karta qatori chiqmaydi va chekdagi karta tekshirilmaydi |
| `PAYMENT_CARD_OWNER` / `CARD_OWNER` | — | Karta egasi: chekdagi qabul qiluvchi ismi shu bilan solishtiriladi |
| `PAYMENT_LOG_CHAT_ID`, `PAYMENT_LOG_THREAD_ID` | — | Cheklar yuboriladigan guruh / topic (bo‘lmasa karta egasi yoki asosiy admin lichkasiga) |
| `CARD_OWNER_ID`, `CARD_OWNER_NAME` | — | Chekda belgilanadigan va «✅ Pul tushdi / ❌ Pul tushmadi» bosa oladigan yagona odam (Adminlar bosa olmaydi; kiritilmasa hech kim tasdiqlay olmaydi) |
| `PAYMENT_LOG_AUTO_SEND` | — | Standart: `true` |
| `MAX_RECEIPT_AGE_DAYS` | — | Standart: `45`. Bundan eski chek rad etiladi; `0` — cheklovsiz |
| `LESSON_DURATION_MINUTES` | — | Standart: 90 |
| `BACKUP_CHAT_ID`, `BACKUP_THREAD_ID` | — | Arxiv hisobot manzili (bo‘lmasa birinchi admin) |
| `SHEETS_MIRROR` | — | Standart: `1`. `0` — favqulodda holat: to‘g‘ridan-to‘g‘ri Google Sheets bilan ishlash |
| `WEBAPP_URL` | — | Admin Mini App’ning tashqi `https://` manzili, masalan `https://app.example.uz/app/`. Bo‘sh bo‘lsa Mini App o‘chiq, bot odatdagidek ishlaydi |
| `WEBAPP_HOST`, `WEBAPP_PORT` | — | Mini App shu serverda tinglaydigan manzil. Standart: `127.0.0.1` va `8088` |
| `CENTER_*` | — | Mehmonlar uchun markaz ma'lumotlari (bo‘shlari ko‘rsatilmaydi) |

> `.env`, `*.json` (shu jumladan `credentials.json`) va `*.db` fayllari `.gitignore`da — ularni hech qachon commit qilmang.

### 5.5. Qo‘lda ishga tushirish

```bash
python main.py
```

### 5.6. Testlar

Testlar Telegram, Google Sheets yoki Gemini'ga ulanmaydi (xotiradagi soxta varaqlar va vaqtinchalik SQLite):

```bash
pip install -r requirements-dev.txt
```

```bash
python -m pytest
```

### 5.7. `systemd` xizmati (`mishkat_bot`)

`/etc/systemd/system/mishkat_bot.service` (yo‘l va foydalanuvchini o‘zingiznikiga moslang):

```ini
[Unit]
Description=Mishkat NTM Telegram bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=opc
WorkingDirectory=/home/opc/mishkat_bot
ExecStart=/home/opc/mishkat_bot/venv/bin/python main.py
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
```

Boshqaruv buyruqlari:

```bash
sudo systemctl daemon-reload
```

```bash
sudo systemctl enable --now mishkat_bot
```

```bash
sudo systemctl status mishkat_bot
```

```bash
sudo systemctl restart mishkat_bot
```

```bash
sudo journalctl -u mishkat_bot -f
```

### 5.8. Yangilash

```bash
cd /home/opc/mishkat_bot && git pull && venv/bin/pip install -r requirements.txt && sudo systemctl restart mishkat_bot
```

### 5.9. Zaxira nusxa

Bot o‘zi har kuni **03:30** da (Toshkent) SQLite nusxasini oladi, tekshiradi, siqadi (`.db.gz`) va
`BACKUP_CHAT_ID`ga yuboradi (bo‘lmasa birinchi adminga). Serverda `data/backups` ichida oxirgi 14 tasi turadi.

Eski `backup.py` (qisqa hisobot bilan) ham ishlayveradi:

`backup.py` SQLite bazasining nusxasini va qisqa hisobotni `BACKUP_CHAT_ID`ga yuboradi
(standart nusxa papkasi `/home/opc/backups`). Uni `cron` orqali, masalan har kuni, ishga tushiring:

```bash
crontab -e
```

```text
0 23 * * * /home/opc/mishkat_bot/venv/bin/python /home/opc/mishkat_bot/backup.py
```

---

### 5.10. 📱 Admin Mini App

Telegram ichida ochiladigan ilova: `Bugun`, `To‘lovlar`, `O‘quv`, `Boshqaruv`. **Faqat Adminlar uchun**: tugma faqat Adminlar chatida turadi, server esa har bir so‘rovda Telegram imzosini (`initData`, 24 soat) va Admin huquqini qayta tekshiradi (`401` / `403`). Kod: `app/webapp/`.

Telegram faqat `https://` manzilni ochadi, shuning uchun serverda HTTPS proksi kerak. Ikki yo‘ldan **bittasini** tanlang.

**A) Caddy + domen** (sertifikatni o‘zi oladi). Domenning `A` yozuvi server IP’siga qaragan bo‘lsin; Oracle Cloud’dagi Security List’da va serverdagi `firewalld`da 80 va 443-portlar ochiq bo‘lsin. `/etc/caddy/Caddyfile`:

```
app.example.uz {
    reverse_proxy 127.0.0.1:8088
}
```

**B) Cloudflare Tunnel** (port ochish kerak emas, domen Cloudflare’da bo‘lishi kerak). `~/.cloudflared/config.yml`:

```yaml
tunnel: TUNNEL_ID
credentials-file: /home/opc/.cloudflared/TUNNEL_ID.json
ingress:
  - hostname: app.example.uz
    service: http://127.0.0.1:8088
  - service: http_status:404
```

Keyin `.env` ga qo‘shing va botni qayta ishga tushiring:

```env
WEBAPP_URL=https://app.example.uz/app/
WEBAPP_HOST=127.0.0.1
WEBAPP_PORT=8088
```

```bash
sudo systemctl restart mishkat_bot
```

Bir daqiqa ichida har bir Admin chatida `📱 Mini App` tugmasi va `📋 Bugun` bo‘limida shu nomli tugma chiqadi. O‘chirish uchun `WEBAPP_URL` ni olib tashlab, botni qayta ishga tushiring: tugmalar o‘zi yo‘qoladi. `8088`-portni internetga ochmang.

> «Sababli» belgisi faqat Mini App’da ko‘rinadi: jadvalda u `❌` bo‘lib turadi, hisob-kitob o‘zgarmaydi.

---

## 6. Qo‘shimcha hujjatlar

- [`docs/AI_VOICE_GUIDE_UZ.md`](docs/AI_VOICE_GUIDE_UZ.md) — AI yordamchi buyruqlari rollar bo‘yicha.
- [`docs/NON_ADMIN_MESSAGE_TEMPLATES.md`](docs/NON_ADMIN_MESSAGE_TEMPLATES.md) — Ustoz, Talaba va Ota-onaga boradigan xabar shablonlari.

---

<p align="center"><b>Mishkat NTM Ma'muriyati</b> · <b>Мишкат НТМ Маъмурияти</b></p>
