# Metflix: Bot (Render) + Mini App (Vercel)

Do hisse hain, ek hi GitHub repo mein:

| Hissa | Kahan chalta hai | Files |
|---|---|---|
| **Bot + library API** (Python) | Render (jaisa abhi) | `backend/*.py` ko repo ke **root** mein daalo |
| **Mini App** (Next.js, JSX) | Vercel (free) | `miniapp/` folder (neeche list) |

SQL dobara chalane ki zaroorat **nahi** (`movie_requests` + `ready_at` pehle hi bana hai).

---

## Step 1: Render (bot)
1. Repo ke root mein ye 12 files daalo (purani `app.py` replace karo): `app.py config.py textutil.py tgapi.py tmdb.py library.py requests_db.py autonotify.py handlers.py miniapp_auth.py catalog.py miniapp.py`
2. `requirements.txt` wahi rahega (Flask, requests, python-dotenv, gunicorn).
3. Start command pehle jaisa: `python app.py`. Abhi deploy karo (env var neeche Step 3 mein).

## Step 2: Vercel (Mini App)
1. Repo mein `miniapp/` folder banao aur ye files daalo (path bilkul aise):
```
miniapp/package.json
miniapp/next.config.js
miniapp/.gitignore
miniapp/app/layout.jsx
miniapp/app/page.jsx
miniapp/app/globals.css
miniapp/app/api/tmdb/route.js
miniapp/lib/tmdb.js
miniapp/lib/client.js
miniapp/components/ctx.jsx
miniapp/components/ui.jsx
miniapp/components/App.jsx
miniapp/components/Home.jsx
miniapp/components/Explore.jsx
miniapp/components/Search.jsx
miniapp/components/Detail.jsx
miniapp/components/Me.jsx
```
2. vercel.com par GitHub se login, **Add New → Project**, apni repo chuno.
3. **Root Directory = `miniapp`** (zaroor).
4. **Environment Variables** daalo:
   - `TMDB_API_KEY` = tumhari TMDB v3 key
   - `NEXT_PUBLIC_API_URL` = Render ka URL, jaise `https://tumhara-bot.onrender.com` (aakhir mein `/` nahi)
5. Deploy. Mil jayega URL, jaise `https://metflix-app.vercel.app`.

## Step 3: Dono ko jodo
1. Render, Environment: `MINIAPP_ORIGIN` = Vercel ka URL (bina `/` ke). Redeploy.
2. BotFather, `/mybots`, bot, **Bot Settings**, **Configure Mini App**, URL = **Vercel ka URL** (ab `/app` nahi).
3. Bot mein `/start`, **Open Metflix App**.

---

## Cache kaise kaam karta hai (TMDB baar-baar hit nahi hota)
1. **Vercel Data Cache**: har TMDB list sab users ke liye shared rehti hai. Home/rows 30 min, search 10 min, detail 6 ghante. Chahe 1000 log kholein, TMDB ko ek hi baar poochha jata hai.
2. **CDN**: har jawab `s-maxage` ke saath jata hai, to Vercel edge repeat requests function chalaye bina de deta hai.
3. **Phone ka cache** (memory + localStorage): app agli baar turant khulta hai, aur purana jawab dikhate hue peeche se refresh hota hai.
4. Render par library ka "available hai ya nahi" 15 min cache hota hai, aur upload par apne aap saaf hota hai.

## Agar kuch na chale
- **Blank / "Something went wrong"**: Render par `MINIAPP_ORIGIN` Vercel URL se bilkul match hona chahiye (https, bina `/`).
- **Rows khaali**: Vercel par `TMDB_API_KEY` check karo, phir Redeploy.
- **"Open inside Telegram"**: browser mein nahi, bot ke button se kholo.
- **Pehli baar slow**: Render free plan so jata hai. cron-job.org par har 5 min `https://tumhara-bot.onrender.com/tick` hit karwa do.
