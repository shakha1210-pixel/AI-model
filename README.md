# Apeiron

**Apeiron** — ko‘p provayderli AI yordamchi va agentlar workspace’i. Foydalanuvchi AI provayderini ulaydi, modelni tanlaydi, o‘z agentini sozlaydi va loyihalar hamda suhbatlarini boshqaradi.

Repository: https://github.com/shakha1210-pixel/AI-model

## Hozirgi imkoniyatlar

- **AI chat** — Claude va Gemini bilan chat hamda streaming javoblar.
- **Ko‘p provayderli gateway** — OpenAI-compatible provayderlar, Anthropic va Gemini adapterlari.
- **Provider Manager** — API kalitini serverda shifrlab saqlash, ulanishni tekshirish va modellar ro‘yxatini olish.
- **Agent Builder** — foydalanuvchiga tegishli agentlarni yaratish, sozlash va o‘chirish.
- **Agent Run** — tanlangan provayder/model bilan bir martalik matnli ishga tushirish.
- **Projects** — suhbat va matnli fayllarni loyihalar bo‘yicha tartiblash.
- **Hisob va xavfsizlik** — autentifikatsiya, foydalanuvchi ma’lumotlarini ajratish, so‘rovlarni cheklash va Google OAuth.
- **Ko‘p tilli interfeys** — o‘zbek, ingliz, rus, turk, arab va qoraqalpoq tillari.

Funksiyalar muhit o‘zgaruvchilari bilan boshqariladi. Agent tool execution va haqiqiy izolyatsiyalangan code sandbox hozircha production uchun yoqilmasligi kerak.

## Texnologiyalar

- Backend: Python 3.10+, FastAPI, SQLAlchemy
- Frontend: frontend/ ichidagi HTML, CSS va Vanilla JavaScript
- Ma’lumotlar bazasi: SQLite (lokal); production uchun doimiy disk yoki PostgreSQL migratsiyasi rejalashtiriladi
- Provider adapterlari: OpenAI-compatible, Anthropic Messages, Google Gemini
- Testlar: pytest va Node.js frontend syntax checks

**Muhim:** repository ichida src/ va Vite konfiguratsiyasi ham bor, ammo hozirgi FastAPI runtime frontend/ papkasini bevosita serve qiladi. Render deploy ko‘rsatmasi shu amaldagi runtime uchun yozilgan; Vite build hozirgi backend start jarayonining sharti emas.

## Lokal ishga tushirish

Python 3.10 yoki undan yangisini o‘rnating.

~~~bash
git clone https://github.com/shakha1210-pixel/AI-model.git
cd AI-model
python -m venv .venv
# macOS / Linux
source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
~~~

Muhit faylini yarating:

~~~bash
cp .env.example .env
~~~

Windows PowerShell’da:

~~~powershell
Copy-Item .env.example .env
~~~

.env ichida kerakli AI provider kalitlarini kiriting. Autentifikatsiyani yoqishda kamida quyidagilarni sozlang:

~~~env
ENABLE_DATABASE=true
ENABLE_AUTH=true
ENABLE_RATE_LIMIT=true
ENABLE_PROJECTS=true
ENABLE_TOOLS=false
JWT_SECRET=<kamida 32 belgili tasodifiy maxfiy qiymat>
~~~

Provider API kalitlari bo‘lmasa, tegishli AI funksiyalari ishlamaydi. Yangi email/parol ro‘yxatdan o‘tish email tasdiqlashni talab qiladigan versiyada SMTP ham sozlangan bo‘lishi kerak; SMTP sozlanmaguncha bu oqim xavfsiz tarzda xato qaytaradi. Gmail uchun oddiy parol emas, Google App Password ishlatiladi.

Serverni ishga tushiring:

~~~bash
uvicorn main:app --reload
~~~

- Ilova: http://127.0.0.1:8000
- Health check: http://127.0.0.1:8000/health

## Render’ga deploy

Render Web Service uchun amaldagi buyruqlar va xavfsiz muhit sozlamalari:
docs/RENDER_DEPLOYMENT.md.

Qisqacha:
- Build: pip install -r requirements.txt
- Start: uvicorn main:app --host 0.0.0.0 --port $PORT
- Health check: /health
- ENABLE_TOOLS=false qoldiring; bu versiyada foydalanuvchi Python kodini bajarish butunlay o‘chirilgan.
- SQLite ishlatilsa, ma’lumotlar yo‘qolmasligi uchun persistent disk talab qilinadi.
- Secret’larni GitHub’ga yoki chatga joylamang; Render Environment’da kiriting.

## Testlar

~~~bash
pytest -q
~~~

Frontend JavaScript fayllari uchun Node.js syntax check CI workflow’da bajariladi. GitHub Actions testlari Python 3.10–3.12 muhitlarida ishlaydi.

## Muhim xavfsizlik eslatmalari

1. .env faylini commit qilmang. .env.example faqat bo‘sh namuna.
2. JWT_SECRET va PROVIDER_CREDENTIALS_ENCRYPTION_KEY qiymatlarini kuchli tasodifiy yarating va xavfsiz backup qiling. Encryption key yo‘qolsa, saqlangan provider kalitlarini qayta ochib bo‘lmaydi.
3. Foydalanuvchi Python kodini bajarish ushbu versiyada fail-closed tarzda o‘chirilgan. ENABLE_TOOLS=true server ishga tushishini to‘xtatadi; CODE_EXECUTION_SANDBOX_CONFIRMED=true hech qanday izolyatsiya yaratmaydi. Qayta yoqish uchun alohida, haqiqiy sandbox runner integratsiyasi va xavfsizlik testlari talab qilinadi.
4. Production’da ALLOWED_ORIGINS ni aniq domen(lar) bilan cheklang; * ishlatmang.
5. Bir nechta server instance uchun in-memory rate limit va OAuth state saqlash yetarli emas; Redis yoki umumiy saqlash qatlamiga o‘tish kerak.
6. Foydalanuvchi JWT tokenlari hozir frontend localStorage’da saqlanadi. Production xavfsizlik roadmap’ida HttpOnly cookie va CSRF himoyasiga migratsiya bor.

## Hissa qo‘shish

Katta o‘zgarishlarni alohida branch va Pull Request orqali kiriting. Har bir PR’da:
- o‘zgarish maqsadini va xavfsizlik ta’sirini yozing;
- testlarni qo‘shing yoki yangilang;
- bajarilmagan funksiyani tayyor deb ko‘rsatmang;
- deploy yoki merge holatini aniq belgilang.

## English summary

Apeiron is a multi-provider AI assistant and agent workspace built with FastAPI and a static HTML/CSS/JavaScript frontend. It includes provider connections, agent configuration and one-turn execution, projects, authentication, and multilingual UI. See the deployment guide for Render setup and review the security notes before production use.


### Google Docs token storage

Google Docs ulanishini yoqish uchun `ENABLE_GOOGLE_DOCS_TOOL=true` bilan birga
`ENABLE_DATABASE=true` va `GOOGLE_DOCS_TOKEN_ENCRYPTION_KEY` sozlanishi shart.
Access/refresh tokenlar ma'lumotlar bazasida Fernet bilan shifrlangan holda
saqlanadi. Kalitni quyidagicha yarating va Render Environment'da maxfiy qiymat
sifatida saqlang:

```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Kalitni yo'qotmang yoki o'zgartirmang: eski tokenlarni ochib bo'lmaydi va
foydalanuvchilar Google Docs hisobini qayta ulashlari kerak bo'ladi. Kalitni
Git'ga yoki chatga joylamang. Production uchun doimiy PostgreSQL bazasidan
foydalaning; SQLite fayli ephemeral deploy diskida yo'qolishi mumkin.
