import os
import csv
import io
from datetime import datetime
from typing import Optional
from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Request
from fastapi.responses import StreamingResponse
import stripe

app = FastAPI(title="Free Indie Stream & Ad-Supported Radio API")

stripe.api_key = os.getenv("STRIPE_SECRET_KEY", "sk_test_your_key")
STRIPE_WEBHOOK_SECRET = os.getenv("STRIPE_WEBHOOK_SECRET", "whsec_your_secret")

# In-memory storage (Upgrade to PostgreSQL / Supabase when scaling)
ARTISTS_DB = {}
TRACKS_DB = []
PLAY_LOGS_DB = []
ACTIVE_ADS_DB = [
    {"id": "ad_1", "sponsor": "Station Sponsor", "audio_url": "https://example.com", "remaining_plays": 9999}
]
PROMO_PACKAGES = {
    "promo_25": {"name": "25x Prime Radio Spins + Shoutout", "price_cents": 2900, "spins": 25},
    "promo_100": {"name": "100x Heavy Rotation Spins + App Banner", "price_cents": 8900, "spins": 100},
}
INTERVIEW_SLOTS_DB = [
    {"id": 1, "datetime": "2026-12-29T19:00:00Z", "booked_by": None, "price_cents": 2500},
    {"id": 2, "datetime": "2026-12-29T20:00:00Z", "booked_by": None, "price_cents": 2500},
]

# ---------------------------------------------------------
# 1. FREE ARTIST SIGNUP & INSTANT TRACK UPLOAD
# ---------------------------------------------------------
@app.post("/api/artists/register")
async def register_free_artist(
    artist_name: str = Form(...),
    email: str = Form(...),
    pro_affiliation: str = Form("None")
):
    """Free instant onboarding for independent artists."""
    ARTISTS_DB[email] = {
        "artist_name": artist_name,
        "pro_affiliation": pro_affiliation,
        "joined_at": datetime.utcnow().isoformat()
    }
    return {"status": "registered", "artist": ARTISTS_DB[email]}

@app.post("/api/tracks/upload")
async def upload_track(
    artist_email: str = Form(...),
    title: str = Form(...),
    isrc: str = Form(...),
    iswc: Optional[str] = Form(""),
    composer_splits: str = Form("100% Artist"),
    audio_file: UploadFile = File(...)
):
    """Allows any registered artist to upload tracks for free."""
    artist = ARTISTS_DB.get(artist_email)
    if not artist:
        raise HTTPException(status_code=404, detail="Please register an artist profile first.")

    os.makedirs("uploads", exist_ok=True)
    file_path = f"uploads/{isrc}_{audio_file.filename}"
    with open(file_path, "wb") as f:
        f.write(await audio_file.read())

    track = {
        "track_id": len(TRACKS_DB) + 1,
        "artist_name": artist["artist_name"],
        "artist_email": artist_email,
        "pro_affiliation": artist["pro_affiliation"],
        "title": title,
        "isrc": isrc,
        "iswc": iswc,
        "composer_splits": composer_splits,
        "file_path": file_path,
        "streams": 0,
        "promo_spins_remaining": 0
    }
    TRACKS_DB.append(track)
    return {"status": "live", "track": track}

# ---------------------------------------------------------
# 2. AD-SUPPORTED STREAMING QUEUE & PLAY LOGGER
# ---------------------------------------------------------
@app.get("/api/stream/next-ad")
async def get_next_audio_ad():
    """Called by the player every 3-4 songs to serve a monetized audio ad."""
    available_ads = [ad for ad in ACTIVE_ADS_DB if ad["remaining_plays"] > 0]
    if not available_ads:
        return {"ad": None}
    
    ad = available_ads[0]
    ad["remaining_plays"] -= 1
    return {"ad": ad}

@app.post("/api/stream/log-play")
async def log_play(track_id: int = Form(...), seconds_played: int = Form(...), listeners: int = Form(1)):
    """Logs organic and promo plays for royalty cue sheets."""
    track = next((t for t in TRACKS_DB if t["track_id"] == track_id), None)
    if not track:
        raise HTTPException(status_code=404, detail="Track not found")

    if seconds_played >= 30:
        track["streams"] += 1
        if track["promo_spins_remaining"] > 0:
            track["promo_spins_remaining"] -= 1

    PLAY_LOGS_DB.append({
        "timestamp_utc": datetime.utcnow().isoformat(),
        "track_title": track["title"],
        "artist_name": track["artist_name"],
        "pro_affiliation": track["pro_affiliation"],
        "isrc": track["isrc"],
        "iswc": track["iswc"],
        "composer_splits": track["composer_splits"],
        "duration_seconds": seconds_played,
        "listeners": listeners
    })
    return {"status": "logged", "streams": track["streams"], "promo_spins_left": track["promo_spins_remaining"]}

@app.get("/api/royalties/cue-sheet")
async def export_cue_sheet():
    """Exports CSV cue sheet for PRO / SoundExchange / MLC reporting."""
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=[
        "timestamp_utc", "track_title", "artist_name", "pro_affiliation",
        "isrc", "iswc", "composer_splits", "duration_seconds", "listeners"
    ])
    writer.writeheader()
    writer.writerows(PLAY_LOGS_DB)
    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=indie_station_cue_sheet.csv"}
    )

# ---------------------------------------------------------
# 3. PAID RADIO PROMO PACKAGES & INTERVIEW BOOKING
# ---------------------------------------------------------
@app.post("/api/promo/buy-package")
async def buy_radio_promo(track_id: int = Form(...), package_key: str = Form(...)):
    """Creates a Stripe checkout session for guaranteed radio rotation spins."""
    pkg = PROMO_PACKAGES.get(package_key)
    track = next((t for t in TRACKS_DB if t["track_id"] == track_id), None)
    if not pkg or not track:
        raise HTTPException(status_code=400, detail="Invalid track or promo package")

    session = stripe.checkout.Session.create(
        payment_method_types=["card"],
        line_items=[{
            "price_data": {
                "currency": "usd",
                "product_data": {"name": f"{pkg['name']} - {track['title']}"},
                "unit_amount": pkg["price_cents"],
            },
            "quantity": 1,
        }],
        mode="payment",
        metadata={"type": "radio_promo", "track_id": str(track_id), "spins": str(pkg["spins"])},
        success_url="https://yourplatform.com",
        cancel_url="https://yourplatform.com",
    )
    return {"checkout_url": session.url}

@app.get("/api/interviews/slots")
async def list_interview_slots():
    """Returns available on-air interview slots."""
    return [s for s in INTERVIEW_SLOTS_DB if s["booked_by"] is None]

@app.post("/api/interviews/book")
async def book_interview(slot_id: int = Form(...), artist_email: str = Form(...)):
    """Creates a Stripe checkout session to lock in an on-air interview slot."""
    slot = next((s for s in INTERVIEW_SLOTS_DB if s["id"] == slot_id and s["booked_by"] is None), None)
    if not slot:
        raise HTTPException(status_code=400, detail="Slot unavailable")

    session = stripe.checkout.Session.create(
        payment_method_types=["card"],
        line_items=[{
            "price_data": {
                "currency": "usd",
                "product_data": {"name": f"On-Air Radio Interview ({slot['datetime']})"},
                "unit_amount": slot["price_cents"],
            },
            "quantity": 1,
        }],
        mode="payment",
        metadata={"type": "interview_booking", "slot_id": str(slot_id), "artist_email": artist_email},
        success_url="https://yourplatform.com",
        cancel_url="https://yourplatform.com",
    )
    return {"checkout_url": session.url}

@app.post("/api/webhooks/stripe")
async def stripe_webhook(request: Request):
    """Credits promo spins or confirms interview slots upon Stripe payment."""
    payload = await request.body()
    sig_header = request.headers.get("stripe-signature")
    event = stripe.Webhook.construct_event(payload, sig_header, STRIPE_WEBHOOK_SECRET)

    if event["type"] == "checkout.session.completed":
        meta = event["data"]["object"].get("metadata", {})
        if meta.get("type") == "radio_promo":
            track = next((t for t in TRACKS_DB if t["track_id"] == int(meta["track_id"])), None)
            if track:
                track["promo_spins_remaining"] += int(meta["spins"])
        elif meta.get("type") == "interview_booking":
            slot = next((s for s in INTERVIEW_SLOTS_DB if s["id"] == int(meta["slot_id"])), None)
            if slot:
                slot["booked_by"] = meta["artist_email"]

    return {"status": "ok"}

