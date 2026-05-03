from datetime import datetime, timedelta
import secrets
import string

from utils.db import get_db
from ai.context_engine.context_builder import build_context
from ai.context_engine.decision_engine import get_activity_recommendation
from services.location_service import find_nearby_gyms


def row_to_dict(row):
    return dict(row) if row else None


def list_to_dicts(rows):
    return [dict(row) for row in rows]


def get_user_bundle(user_id=1):
    conn = get_db()
    try:
        user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        profile = conn.execute("SELECT * FROM user_profiles WHERE user_id = ?", (user_id,)).fetchone()
        points = conn.execute(
            "SELECT COALESCE(SUM(points), 0) AS total FROM point_transactions WHERE user_id = ?",
            (user_id,),
        ).fetchone()["total"]
        tiers = list_to_dicts(conn.execute("SELECT * FROM tiers ORDER BY points_required ASC").fetchall())
        current_tier = tiers[0] if tiers else None
        next_tier = None
        for tier in tiers:
            if points >= tier["points_required"]:
                current_tier = tier
            elif next_tier is None:
                next_tier = tier
        return {
            "user": row_to_dict(user),
            "profile": row_to_dict(profile),
            "points": points,
            "tiers": tiers,
            "current_tier": current_tier,
            "next_tier": next_tier,
        }
    finally:
        conn.close()


VALID_ENERGY_LEVELS = {"low", "medium", "high"}
VALID_STRESS_LEVELS = {"low", "medium", "high"}
VALID_GOALS = {"movement", "fitness", "relax", "recovery"}
VALID_LOCATION_TYPES = {"home", "gym", "outdoor", "any"}
VALID_SOCIAL_PREFERENCES = {"solo", "small_group", "friends", "community"}

AVATAR_STYLE_OPTIONS = [
    {"value": "spark", "label": "Spark", "emoji": "✨", "description": "Energia positiva e stile luminoso."},
    {"value": "zen", "label": "Zen", "emoji": "🧘", "description": "Calmo, centrato e rilassato."},
    {"value": "pulse", "label": "Pulse", "emoji": "⚡", "description": "Dinamico, deciso e pronto a muoversi."},
    {"value": "moon", "label": "Moon", "emoji": "🌙", "description": "Equilibrato, introspettivo e morbido."},
]
AVATAR_COLOR_OPTIONS = [
    {"value": "ruby", "label": "Ruby", "swatch": "#b6060c"},
    {"value": "coral", "label": "Coral", "swatch": "#ef6a6a"},
    {"value": "ocean", "label": "Ocean", "swatch": "#4a88d8"},
    {"value": "forest", "label": "Forest", "swatch": "#2d9c6f"},
]
AVATAR_ACCESSORY_OPTIONS = [
    {"value": "bolt", "label": "Bolt", "emoji": "⚡"},
    {"value": "leaf", "label": "Leaf", "emoji": "🌿"},
    {"value": "star", "label": "Star", "emoji": "⭐"},
    {"value": "wave", "label": "Wave", "emoji": "🌊"},
]


def _normalize_choice(value, valid_values, fallback):
    if value is None:
        return fallback
    text = str(value).strip().lower()
    return text if text in valid_values else fallback


def _parse_int(value, fallback):
    try:
        if value is None or value == "":
            return fallback
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _parse_float(value, fallback):
    try:
        if value is None or value == "":
            return fallback
        return float(value)
    except (TypeError, ValueError):
        return fallback


def get_settings_data(user_id=1):
    bundle = get_user_bundle(user_id)
    conn = get_db()
    try:
        preferences = conn.execute(
            """
            SELECT *
            FROM user_preferences
            WHERE user_id = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (user_id,),
        ).fetchone()
    finally:
        conn.close()

    profile = bundle["profile"] or {}
    preferences_dict = row_to_dict(preferences) or {
        "user_id": user_id,
        "preferred_intensity": profile.get("energy_level", "medium"),
        "preferred_duration": profile.get("available_time", 30),
        "preferred_activity_type": profile.get("goal", "movement"),
    }

    return {
        **bundle,
        "preferences": preferences_dict,
        "options": {
            "energy_levels": ["low", "medium", "high"],
            "stress_levels": ["low", "medium", "high"],
            "goals": ["movement", "fitness", "relax", "recovery"],
            "location_types": ["home", "gym", "outdoor", "any"],
            "social_preferences": ["solo", "small_group", "friends", "community"],
            "preferred_times": ["morning", "lunch", "afternoon", "evening"],
        },
    }


def update_user_settings(user_id, payload):
    bundle = get_user_bundle(user_id)
    profile = bundle["profile"]
    if not profile:
        return {"ok": False, "message": "Profilo utente non trovato."}

    name = (payload.get("name") or profile.get("name") or "").strip() or profile.get("name") or "Utente Movi"
    age = _parse_int(payload.get("age"), profile.get("age") or 30)
    available_time = max(5, min(180, _parse_int(payload.get("available_time"), profile.get("available_time") or 30)))
    latitude = _parse_float(payload.get("latitude"), profile.get("latitude"))
    longitude = _parse_float(payload.get("longitude"), profile.get("longitude"))

    indoor_raw = payload.get("indoor_preference")
    if isinstance(indoor_raw, bool):
        indoor_preference = 1 if indoor_raw else 0
    elif indoor_raw in {"0", "false", "off", "no"}:
        indoor_preference = 0
    elif indoor_raw in {"1", "true", "on", "yes"}:
        indoor_preference = 1
    else:
        indoor_preference = int(profile.get("indoor_preference") or 0)

    energy_level = _normalize_choice(payload.get("energy_level"), VALID_ENERGY_LEVELS, profile.get("energy_level") or "medium")
    stress_level = _normalize_choice(payload.get("stress_level"), VALID_STRESS_LEVELS, profile.get("stress_level") or "medium")
    goal = _normalize_choice(payload.get("goal"), VALID_GOALS, profile.get("goal") or "movement")
    location_type = _normalize_choice(payload.get("location_type"), VALID_LOCATION_TYPES, profile.get("location_type") or "home")
    social_preference = _normalize_choice(
        payload.get("social_preference"),
        VALID_SOCIAL_PREFERENCES,
        profile.get("social_preference") or "solo",
    )
    preferred_time = payload.get("preferred_time") or profile.get("preferred_time") or "morning"
    fitness_level = (payload.get("fitness_level") or profile.get("fitness_level") or "medium").strip().lower()
    mood = (payload.get("mood") or profile.get("mood") or "").strip() or None

    preferred_intensity = _normalize_choice(payload.get("preferred_intensity"), VALID_ENERGY_LEVELS, energy_level)
    preferred_duration = max(5, min(180, _parse_int(payload.get("preferred_duration"), available_time)))
    preferred_activity_type = _normalize_choice(payload.get("preferred_activity_type"), VALID_GOALS, goal)

    conn = get_db()
    try:
        conn.execute(
            """
            UPDATE user_profiles
            SET name = ?,
                age = ?,
                energy_level = ?,
                stress_level = ?,
                mood = ?,
                goal = ?,
                fitness_level = ?,
                available_time = ?,
                preferred_time = ?,
                location_type = ?,
                latitude = ?,
                longitude = ?,
                indoor_preference = ?,
                social_preference = ?,
                last_active = CURRENT_TIMESTAMP
            WHERE user_id = ?
            """,
            (
                name,
                age,
                energy_level,
                stress_level,
                mood,
                goal,
                fitness_level,
                available_time,
                preferred_time,
                location_type,
                latitude,
                longitude,
                indoor_preference,
                social_preference,
                user_id,
            ),
        )

        existing_pref = conn.execute(
            "SELECT id FROM user_preferences WHERE user_id = ? ORDER BY id DESC LIMIT 1",
            (user_id,),
        ).fetchone()
        if existing_pref:
            conn.execute(
                """
                UPDATE user_preferences
                SET preferred_intensity = ?,
                    preferred_duration = ?,
                    preferred_activity_type = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    preferred_intensity,
                    preferred_duration,
                    preferred_activity_type,
                    existing_pref["id"],
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO user_preferences
                (user_id, preferred_intensity, preferred_duration, preferred_activity_type)
                VALUES (?, ?, ?, ?)
                """,
                (user_id, preferred_intensity, preferred_duration, preferred_activity_type),
            )

        conn.commit()
        return {"ok": True, "message": "Impostazioni salvate con successo."}
    finally:
        conn.close()


def get_dashboard_data(user_id=1):
    bundle = get_user_bundle(user_id)
    conn = get_db()
    try:
        mission = conn.execute(
            """
            SELECT um.id AS user_mission_id, um.progress, um.completed, m.*
            FROM user_missions um
            JOIN missions m ON m.id = um.mission_id
            WHERE um.user_id = ?
            ORDER BY um.completed ASC, m.reward_points DESC, um.id ASC
            LIMIT 1
            """,
            (user_id,),
        ).fetchone()

        bookings = list_to_dicts(
            conn.execute(
                """
                SELECT b.id, b.status, b.payment_status, b.final_price_eur, b.discount_eur,
                       ts.start_at, g.name AS gym_name, a.name AS activity_name
                FROM bookings b
                JOIN time_slots ts ON ts.id = b.slot_id
                JOIN gyms g ON g.id = ts.gym_id
                JOIN activities a ON a.id = ts.activity_id
                WHERE b.user_id = ?
                ORDER BY ts.start_at ASC
                LIMIT 3
                """,
                (user_id,),
            ).fetchall()
        )
        activities = list_to_dicts(conn.execute("SELECT * FROM activities").fetchall())
        nearby_slots = list_to_dicts(
            conn.execute(
                """
                SELECT ts.id, ts.start_at, ts.price_eur, g.name AS gym_name, a.name AS activity_name, a.goal
                FROM time_slots ts
                JOIN gyms g ON g.id = ts.gym_id
                JOIN activities a ON a.id = ts.activity_id
                WHERE ts.status = 'scheduled'
                ORDER BY ts.start_at ASC
                LIMIT 4
                """
            ).fetchall()
        )
        gyms = list_to_dicts(
            conn.execute(
                """
                SELECT g.id, g.name, g.city, g.latitude, g.longitude
                FROM gyms g
                ORDER BY g.name ASC
                """
            ).fetchall()
        )
    finally:
        conn.close()

    profile = bundle.get("profile") or {}
    lat = profile.get("latitude")
    lon = profile.get("longitude")

    nearby = []
    if lat is not None and lon is not None:
        nearby = find_nearby_gyms(lat, lon, gyms, radius_km=20)
        for gym in nearby:
            gym["distance_km"] = gym.get("distance", 0)
    else:
        nearby = []
        for gym in gyms[:3]:
            gym_copy = dict(gym)
            gym_copy["distance_km"] = None
            nearby.append(gym_copy)

    recommendation = None
    if bundle["profile"]:
        context = build_context(bundle["profile"])
        valid = [dict(a) for a in activities if a["duration"] <= context["user"]["time"] + 10]
        candidate_pool = valid or [dict(a) for a in activities]
        ranked = sorted(
            candidate_pool,
            key=lambda act: (
                act["goal"] == context["user"]["goal"],
                act["location_type"] == context["user"]["location"],
                act["intensity"] == context["user"]["energy"],
                -abs(act["duration"] - context["user"]["time"]),
            ),
            reverse=True,
        )
        if ranked:
            recommendation = {
                "activity": ranked[0],
                "reason": "Scelta in base al tuo obiettivo, al tempo disponibile e al contesto della giornata.",
                "alternatives": [row["name"] for row in ranked[1:3]],
            }

    return {
        **bundle,
        "mission": row_to_dict(mission),
        "bookings": bookings,
        "upcoming": bookings,
        "nearby_slots": nearby_slots,
        "nearby": nearby,
        "recommendation": recommendation,
    }


def get_discover_data(user_id=1, goal=None):
    bundle = get_user_bundle(user_id)
    conn = get_db()
    try:
        if goal:
            slots_query = """
                SELECT ts.*, g.name AS gym_name, g.address, g.city, g.latitude, g.longitude,
                       a.name AS activity_name, a.goal, a.intensity, a.duration, a.location_type
                FROM time_slots ts
                JOIN gyms g ON g.id = ts.gym_id
                JOIN activities a ON a.id = ts.activity_id
                WHERE ts.status = 'scheduled' AND a.goal = ?
                ORDER BY ts.start_at ASC
            """
            slots_rows = conn.execute(slots_query, (goal,)).fetchall()
        else:
            slots_query = """
                SELECT ts.*, g.name AS gym_name, g.address, g.city, g.latitude, g.longitude,
                       a.name AS activity_name, a.goal, a.intensity, a.duration, a.location_type
                FROM time_slots ts
                JOIN gyms g ON g.id = ts.gym_id
                JOIN activities a ON a.id = ts.activity_id
                WHERE ts.status = 'scheduled'
                ORDER BY ts.start_at ASC
            """
            slots_rows = conn.execute(slots_query).fetchall()

        slots = list_to_dicts(slots_rows)
        gyms = list_to_dicts(
            conn.execute(
                """
                SELECT g.*,
                       COUNT(DISTINCT ga.activity_id) AS activity_count,
                       COUNT(DISTINCT ts.id) AS slot_count
                FROM gyms g
                LEFT JOIN gym_activities ga ON ga.gym_id = g.id
                LEFT JOIN time_slots ts ON ts.gym_id = g.id AND ts.status = 'scheduled'
                GROUP BY g.id
                ORDER BY g.name ASC
                """
            ).fetchall()
        )
    finally:
        conn.close()

    profile = bundle["profile"] or {}
    lat = profile.get("latitude")
    lon = profile.get("longitude")
    if lat is not None and lon is not None:
        for slot in slots:
            slot["distance_hint"] = round(abs(slot["latitude"] - lat) * 111 + abs(slot["longitude"] - lon) * 73, 1)
        slots.sort(key=lambda x: (x["distance_hint"], x["start_at"]))
    else:
        for slot in slots:
            slot["distance_hint"] = None

    return {
        **bundle,
        "gyms": gyms,
        "slots": slots,
        "selected_goal": goal,
    }


def get_rewards_data(user_id=1):
    bundle = get_user_bundle(user_id)
    conn = get_db()
    try:
        rewards = list_to_dicts(conn.execute("SELECT * FROM rewards ORDER BY points_required ASC").fetchall())
        ledger = list_to_dicts(
            conn.execute(
                """
                SELECT *
                FROM point_transactions
                WHERE user_id = ?
                ORDER BY created_at DESC, id DESC
                LIMIT 12
                """,
                (user_id,),
            ).fetchall()
        )
        claimed = list_to_dicts(
            conn.execute(
                """
                SELECT ur.obtained_at, r.name, r.description
                FROM user_rewards ur
                JOIN rewards r ON r.id = ur.reward_id
                WHERE ur.user_id = ?
                ORDER BY ur.obtained_at DESC
                """,
                (user_id,),
            ).fetchall()
        )
    finally:
        conn.close()

    return {
        **bundle,
        "rewards": rewards,
        "ledger": ledger,
        "claimed": claimed,
        "tiers": bundle.get("tiers", []),
        "redeemable_rewards": [reward for reward in rewards if (bundle.get("points") or 0) >= reward.get("points_required", 0)],
    }


def get_business_data():
    conn = get_db()
    try:
        gyms = list_to_dicts(
            conn.execute(
                """
                SELECT g.*,
                       COUNT(DISTINCT ts.id) AS slot_count,
                       COUNT(DISTINCT b.id) AS booking_count,
                       ROUND(COALESCE(SUM(CASE WHEN b.status = 'confirmed' THEN b.final_price_eur ELSE 0 END), 0), 2) AS revenue_demo
                FROM gyms g
                LEFT JOIN time_slots ts ON ts.gym_id = g.id
                LEFT JOIN bookings b ON b.slot_id = ts.id
                GROUP BY g.id
                ORDER BY booking_count DESC, g.name ASC
                """
            ).fetchall()
        )
        recent_bookings = list_to_dicts(
            conn.execute(
                """
                SELECT b.id, b.status, b.payment_status, b.final_price_eur, b.discount_eur,
                       u.email, g.name AS gym_name, a.name AS activity_name, ts.start_at
                FROM bookings b
                JOIN users u ON u.id = b.user_id
                JOIN time_slots ts ON ts.id = b.slot_id
                JOIN gyms g ON g.id = ts.gym_id
                JOIN activities a ON a.id = ts.activity_id
                ORDER BY b.created_at DESC
                LIMIT 10
                """
            ).fetchall()
        )
    finally:
        conn.close()
    return {"gyms": gyms, "recent_bookings": recent_bookings}


def get_onboarding_steps():
    return [
        {
            "title": "1. Benvenuto",
            "summary": "Spieghiamo il valore in pochi secondi: movimento quotidiano, consigli su misura e premi reali.",
            "detail": "L'utente capisce subito che l'app parte dal contesto personale e porta a un'azione concreta.",
        },
        {
            "title": "2. Salute e contesto",
            "summary": "Health data, routine, energia e posizione attivano suggerimenti coerenti con la giornata.",
            "detail": "Nel prototipo web i dati sono seedati; nell'app iOS arrivano da Apple Health e dai sensori di sistema.",
        },
        {
            "title": "3. Obiettivo e stile",
            "summary": "Scelta rapida tra movement, relax, fitness e recovery.",
            "detail": "Questa preferenza influenza Home, Discover, Coach e il reward loop.",
        },
    ]





def get_avatar_options():
    return {
        "styles": AVATAR_STYLE_OPTIONS,
        "colors": AVATAR_COLOR_OPTIONS,
        "accessories": AVATAR_ACCESSORY_OPTIONS,
    }


def get_avatar_data(user_id=1):
    bundle = get_user_bundle(user_id)
    profile = bundle["profile"] or {}
    return {
        **bundle,
        "avatar": {
            "style": profile.get("avatar_style") or "spark",
            "color": profile.get("avatar_color") or "ruby",
            "accessory": profile.get("avatar_accessory") or "bolt",
            "motto": profile.get("avatar_motto") or "",
        },
        "options": get_avatar_options(),
    }


def update_avatar_profile(user_id, payload):
    bundle = get_user_bundle(user_id)
    profile = bundle["profile"]
    if not profile:
        return {"ok": False, "message": "Profilo utente non trovato."}

    style = _normalize_choice(payload.get("avatar_style"), {item["value"] for item in AVATAR_STYLE_OPTIONS}, profile.get("avatar_style") or "spark")
    color = _normalize_choice(payload.get("avatar_color"), {item["value"] for item in AVATAR_COLOR_OPTIONS}, profile.get("avatar_color") or "ruby")
    accessory = _normalize_choice(payload.get("avatar_accessory"), {item["value"] for item in AVATAR_ACCESSORY_OPTIONS}, profile.get("avatar_accessory") or "bolt")
    motto = (payload.get("avatar_motto") or "").strip()[:80]

    conn = get_db()
    try:
        conn.execute(
            '''
            UPDATE user_profiles
            SET avatar_style = ?, avatar_color = ?, avatar_accessory = ?, avatar_motto = ?, last_active = CURRENT_TIMESTAMP
            WHERE user_id = ?
            ''',
            (style, color, accessory, motto, user_id),
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "ok": True,
        "message": "Personaggio salvato. Ora l'esperienza è personalizzata sul tuo stile.",
        "avatar": {
            "style": style,
            "color": color,
            "accessory": accessory,
            "motto": motto,
        },
    }


def get_bookings_data(user_id=1):
    bundle = get_user_bundle(user_id)
    conn = get_db()
    try:
        bookings = list_to_dicts(
            conn.execute(
                """
                SELECT b.*, ts.start_at, ts.end_at, ts.price_eur,
                       g.name AS gym_name, g.address, g.city, g.latitude, g.longitude,
                       a.name AS activity_name, a.duration, a.goal, a.intensity
                FROM bookings b
                JOIN time_slots ts ON ts.id = b.slot_id
                JOIN gyms g ON g.id = ts.gym_id
                JOIN activities a ON a.id = ts.activity_id
                WHERE b.user_id = ?
                ORDER BY ts.start_at ASC
                """,
                (user_id,),
            ).fetchall()
        )
    finally:
        conn.close()

    now = datetime.utcnow()
    upcoming = []
    past = []
    cancelled = []
    for booking in bookings:
        booking_dt = datetime.fromisoformat(str(booking["start_at"]).replace("Z", "+00:00")) if booking.get("start_at") else now
        booking["day_label"] = booking_dt.strftime("%a").upper()
        booking["day_number"] = booking_dt.strftime("%d")
        booking["month_label"] = booking_dt.strftime("%B %Y")
        if booking["status"] == "cancelled":
            cancelled.append(booking)
        elif booking_dt < now or booking["status"] == "completed":
            past.append(booking)
        else:
            upcoming.append(booking)

    focus_list = upcoming or past or cancelled
    calendar_days = []
    if focus_list:
        seen = set()
        for booking in focus_list[:7]:
            key = (booking["month_label"], booking["day_number"])
            if key in seen:
                continue
            seen.add(key)
            calendar_days.append(
                {
                    "label": booking["day_label"],
                    "day": booking["day_number"],
                    "month": booking["month_label"],
                    "active": len(calendar_days) == 0,
                }
            )
    else:
        calendar_days = [{"label": "OGGI", "day": "--", "month": datetime.utcnow().strftime("%B %Y"), "active": True}]

    return {
        **bundle,
        "bookings": bookings,
        "upcoming": upcoming,
        "past": past,
        "cancelled": cancelled,
        "calendar_days": calendar_days,
        "calendar_month": calendar_days[0]["month"] if calendar_days else datetime.utcnow().strftime("%B %Y"),
    }


def get_booking_detail(user_id, booking_id):
    bundle = get_user_bundle(user_id)
    conn = get_db()
    try:
        booking = conn.execute(
            """
            SELECT b.*, ts.start_at, ts.end_at, ts.capacity, ts.available_spots, ts.price_eur,
                   g.name AS gym_name, g.address, g.city, g.latitude, g.longitude,
                   a.name AS activity_name, a.description AS activity_description,
                   a.duration, a.goal, a.intensity, a.location_type
            FROM bookings b
            JOIN time_slots ts ON ts.id = b.slot_id
            JOIN gyms g ON g.id = ts.gym_id
            JOIN activities a ON a.id = ts.activity_id
            WHERE b.id = ? AND b.user_id = ?
            """,
            (booking_id, user_id),
        ).fetchone()
    finally:
        conn.close()

    booking_dict = row_to_dict(booking)
    return {**bundle, "booking": booking_dict}


def get_checkout_data(user_id, slot_id):
    bundle = get_user_bundle(user_id)
    current_tier = bundle["current_tier"] or {"discount_eur": 0, "name": "Seed"}
    conn = get_db()
    try:
        slot = conn.execute(
            """
            SELECT ts.*, g.name AS gym_name, g.address, g.city, g.latitude, g.longitude,
                   a.name AS activity_name, a.description AS activity_description,
                   a.duration, a.goal, a.intensity, a.location_type
            FROM time_slots ts
            JOIN gyms g ON g.id = ts.gym_id
            JOIN activities a ON a.id = ts.activity_id
            WHERE ts.id = ?
            """,
            (slot_id,),
        ).fetchone()
    finally:
        conn.close()

    slot_dict = row_to_dict(slot)
    if not slot_dict:
        return {**bundle, "slot": None}

    discount = float(current_tier.get("discount_eur", 0) or 0)
    service_fee = round(max(1.50, float(slot_dict["price_eur"]) * 0.08), 2)
    subtotal = float(slot_dict["price_eur"])
    final_price = round(max(0.0, subtotal - discount) + service_fee, 2)
    points_earned = int(subtotal * 5)

    payment_preview = {
        "subtotal_eur": round(subtotal, 2),
        "tier_discount_eur": round(discount, 2),
        "service_fee_eur": service_fee,
        "final_price_eur": final_price,
        "points_earned": points_earned,
        "tier_name": current_tier.get("name", "Seed"),
        "otp_note": "Dopo il pagamento generiamo un codice OTP univoco valido per l'ingresso.",
    }
    return {**bundle, "slot": slot_dict, "payment_preview": payment_preview}


def _generate_booking_otp():
    alphabet = string.digits
    return "".join(secrets.choice(alphabet) for _ in range(6))


def create_booking(user_id, slot_id, payment_payload=None):
    bundle = get_user_bundle(user_id)
    current_tier = bundle["current_tier"] or {"discount_eur": 0, "name": "Seed"}
    payment_payload = payment_payload or {}

    conn = get_db()
    try:
        slot = conn.execute(
            """
            SELECT ts.*, a.name AS activity_name, g.name AS gym_name
            FROM time_slots ts
            JOIN activities a ON a.id = ts.activity_id
            JOIN gyms g ON g.id = ts.gym_id
            WHERE ts.id = ?
            """,
            (slot_id,),
        ).fetchone()

        if not slot:
            return {"ok": False, "message": "Slot non trovato."}
        if slot["available_spots"] <= 0:
            return {"ok": False, "message": "Slot esaurito."}

        cardholder = (payment_payload.get("cardholder_name") or "").strip()
        method = (payment_payload.get("payment_method") or "card").strip() or "card"
        card_last4 = "".join(ch for ch in str(payment_payload.get("card_number", "")) if ch.isdigit())[-4:]
        terms_accepted = str(payment_payload.get("terms_accepted", "")).lower() in {"1", "true", "on", "yes"}
        payment_confirmed = str(payment_payload.get("payment_confirmed", "")).lower() in {"1", "true", "on", "yes"}

        if not cardholder:
            return {"ok": False, "message": "Inserisci il nome del titolare per completare il pagamento."}
        if len(card_last4) < 4:
            return {"ok": False, "message": "Inserisci un numero carta valido per il checkout demo."}
        if not terms_accepted:
            return {"ok": False, "message": "Devi accettare termini e policy prima di confermare."}
        if not payment_confirmed:
            return {"ok": False, "message": "Conferma il pagamento per completare la prenotazione."}

        discount = float(current_tier["discount_eur"])
        subtotal = float(slot["price_eur"])
        service_fee = round(max(1.50, subtotal * 0.08), 2)
        final_price = round(max(0.0, subtotal - discount) + service_fee, 2)
        points_earned = int(subtotal * 5)
        otp_code = _generate_booking_otp()
        payment_reference = f"MV-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}-{secrets.randbelow(900)+100}"
        otp_expires_at = slot["start_at"]

        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO bookings
            (user_id, slot_id, status, payment_status, list_price_eur, discount_eur, final_price_eur,
             points_earned, payment_method, payment_reference, payment_confirmed_at, otp_code, otp_expires_at, access_code_status)
            VALUES (?, ?, 'confirmed', 'paid', ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?, ?, 'active')
            """,
            (user_id, slot_id, subtotal, discount, final_price, points_earned, method, payment_reference, otp_code, otp_expires_at),
        )
        booking_id = cursor.lastrowid
        cursor.execute(
            "UPDATE time_slots SET available_spots = available_spots - 1 WHERE id = ?",
            (slot_id,),
        )
        cursor.execute(
            """
            INSERT INTO point_transactions (user_id, points, type, description, booking_id)
            VALUES (?, ?, 'booking_paid', ?, ?)
            """,
            (
                user_id,
                max(30, points_earned),
                f"Prenotazione confermata per {slot['activity_name']} @ {slot['gym_name']}",
                booking_id,
            ),
        )
        conn.commit()
        return {
            "ok": True,
            "message": f"Pagamento confermato e posto riservato per {slot['activity_name']} @ {slot['gym_name']}.",
            "booking_id": booking_id,
            "otp_code": otp_code,
            "payment_reference": payment_reference,
            "card_last4": card_last4,
        }
    finally:
        conn.close()


def regenerate_booking_otp(user_id, booking_id):
    conn = get_db()
    try:
        booking = conn.execute(
            """
            SELECT b.id, b.user_id, b.status, b.payment_status, ts.start_at
            FROM bookings b
            JOIN time_slots ts ON ts.id = b.slot_id
            WHERE b.id = ? AND b.user_id = ?
            """,
            (booking_id, user_id),
        ).fetchone()
        if not booking:
            return {"ok": False, "message": "Prenotazione non trovata."}
        if booking["payment_status"] != "paid":
            return {"ok": False, "message": "Il nuovo OTP è disponibile solo dopo il pagamento."}

        otp_code = _generate_booking_otp()
        conn.execute(
            """
            UPDATE bookings
            SET otp_code = ?, otp_expires_at = ?, access_code_status = 'active'
            WHERE id = ? AND user_id = ?
            """,
            (otp_code, booking["start_at"], booking_id, user_id),
        )
        conn.commit()
        return {"ok": True, "message": "Nuovo codice OTP generato.", "otp_code": otp_code}
    finally:
        conn.close()


def complete_mission(user_id, user_mission_id):
    conn = get_db()
    try:
        row = conn.execute(
            """
            SELECT um.*, m.title, m.reward_points, m.id AS mission_id
            FROM user_missions um
            JOIN missions m ON m.id = um.mission_id
            WHERE um.id = ? AND um.user_id = ?
            """,
            (user_mission_id, user_id),
        ).fetchone()
        if not row:
            return {"ok": False, "message": "Missione non trovata."}
        if row["completed"]:
            return {"ok": False, "message": "Missione già completata."}

        conn.execute(
            """
            UPDATE user_missions
            SET completed = 1, progress = 100, completed_at = ?
            WHERE id = ?
            """,
            (datetime.now().isoformat(), user_mission_id),
        )
        conn.execute(
            """
            INSERT INTO point_transactions (user_id, points, type, description, mission_id)
            VALUES (?, ?, 'mission_completed', ?, ?)
            """,
            (user_id, row["reward_points"], f"Missione completata: {row['title']}", row["mission_id"]),
        )
        conn.commit()
        return {"ok": True, "message": f"Missione completata: {row['title']} (+{row['reward_points']} pt)."}
    finally:
        conn.close()


def verify_booking_otp(gym_id, otp_code):
    otp_code = (otp_code or "").strip()
    if len(otp_code) != 6 or not otp_code.isdigit():
        return {"ok": False, "message": "Inserisci un codice OTP valido a 6 cifre."}

    conn = get_db()
    try:
        booking = conn.execute(
            """
            SELECT b.id, b.status, b.payment_status, b.otp_code, b.access_code_status,
                   ts.start_at, g.id AS gym_id, g.name AS gym_name,
                   a.name AS activity_name, u.email
            FROM bookings b
            JOIN time_slots ts ON ts.id = b.slot_id
            JOIN gyms g ON g.id = ts.gym_id
            JOIN activities a ON a.id = ts.activity_id
            JOIN users u ON u.id = b.user_id
            WHERE b.otp_code = ?
            """,
            (otp_code,),
        ).fetchone()
        if not booking:
            return {"ok": False, "message": "OTP non trovato."}
        if gym_id and booking["gym_id"] != gym_id:
            return {"ok": False, "message": "Questo OTP appartiene a un altro centro."}
        if booking["payment_status"] != "paid":
            return {"ok": False, "message": "Il pagamento non risulta confermato."}
        if booking["access_code_status"] == "used":
            return {"ok": False, "message": "OTP già utilizzato."}

        conn.execute(
            """
            UPDATE bookings
            SET access_code_status = 'used', status = CASE WHEN status = 'confirmed' THEN 'completed' ELSE status END
            WHERE id = ?
            """,
            (booking["id"],),
        )
        conn.commit()
        return {
            "ok": True,
            "message": f"Check-in confermato per {booking['activity_name']} in {booking['gym_name']}.",
            "booking_id": booking["id"],
            "email": booking["email"],
            "activity_name": booking["activity_name"],
        }
    finally:
        conn.close()
