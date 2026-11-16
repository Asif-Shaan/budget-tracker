# ☁️ 100% Virtual Deployment Guide (Google Cloud Run)

Deploy your Agentic AI Budget Tracker to the cloud in under 3 minutes with **zero software installed on your laptop**.

---

### Step 1: Open Google Cloud Shell in Your Browser
1. In your web browser, open the [Google Cloud Console](https://console.cloud.google.com/).
2. Make sure your project is selected at the top: **`kharche2`**.
3. In the top-right bar (next to your profile picture), click the **Activate Cloud Shell** button: `>_`.
4. A virtual Linux terminal will open at the bottom of your browser window.

---

### Step 2: Upload Your Project Files
1. In the Cloud Shell terminal toolbar, click the **three dots menu (`⋮`)** > **Upload**.
2. Select **Folder** (or upload the project files from `D:\Kharche`).
3. Once uploaded, navigate to the folder in Cloud Shell:
   ```bash
   cd Kharche
   ```

---

### Step 3: Deploy to Cloud Run (1 Command)
Copy and paste this single command into Cloud Shell:

```bash
gcloud run deploy budget-tracker \
  --source . \
  --region asia-south1 \
  --allow-unauthenticated \
  --memory 512Mi \
  --set-env-vars TELEGRAM_TOKEN="9098924171:AAHz168RVPxGRVD_cl0-rCc0qHD8iE_aumo",GEMINI_API_KEY="AQ.Ab8RN6IzrI4kHvHSz2H5_sz-9hQL4AYmj74P9DpNjJ83qDnouQ",GOOGLE_SHEET_ID="1Ls_aRUcrrqG9qUAAgJ42pMMnpi2UoICkJryfFNxkck0"
```

1. If Cloud Shell prompts you to **enable APIs** (Cloud Build, Cloud Run, Artifact Registry), type **`Y`** and press Enter.
2. Cloud Build will automatically build your container in the cloud.
3. In about 1–2 minutes, Cloud Run will output your live URL:
   ```text
   Service URL: https://budget-tracker-xyz-el.a.run.app
   ```

---

### Step 4: Link Your Telegram Webhook
Once you get your `Service URL`, run this single command in Cloud Shell (replace `<YOUR_SERVICE_URL>` with your actual URL):

```bash
curl -X POST "https://api.telegram.org/bot9098924171:AAHz168RVPxGRVD_cl0-rCc0qHD8iE_aumo/setWebhook?url=<YOUR_SERVICE_URL>/telegram/kharche_budget_secret_token"
```

Telegram will reply:
```json
{"ok":true,"result":true,"description":"Webhook was set"}
```

---

### 🎉 You Are Done!
Your bot is now live **24 hours a day, 365 days a year**.
- You can turn off your laptop, close the screen, or travel anywhere.
- Every voice note or text sent to Telegram will immediately update your Google Sheet!
