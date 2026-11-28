# Lumina Photos — Private Cloud Photo & Video Library

A clean, Google Photos-inspired web application with multi-user authentication (email or phone number + password), per-user 50 GB quota tracking, mobile-friendly uploads, and pluggable S3-compatible internet cloud storage.

## Run Locally (Desktop + Phone on Wi-Fi)

```powershell
cd C:\Users\ASUS\.gemini\antigravity\scratch\lumina-photos
.\.venv\Scripts\uvicorn.exe app.main:app --host 0.0.0.0 --port 8000
```

- Open `http://localhost:8000` on your computer.
- Open `http://<YOUR_PC_LAN_IP>:8000` on your phone (on the same Wi-Fi) to upload photos and videos directly from your phone gallery or camera. You can also **Add to Home Screen** on iOS/Android.

## Connect Zero-Local-Storage Internet Cloud Storage

Each user (or the server admin via environment variables) can connect an S3-compatible cloud bucket in **Cloud Storage** settings:
- **Cloudflare R2** (10 GB free/month, zero egress fees)
- **Backblaze B2** (10 GB free)
- **Storj DCS** (25 GB free)
- **AWS S3 / Wasabi / MinIO**

Once connected, uploaded photos and videos stream directly to your cloud bucket and do not consume local disk space.
