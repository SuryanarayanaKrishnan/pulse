"""Prints two shell exports with signed test tokens for two different users (CI job "Two phones").

Uses SUPABASE_JWT_SECRET (HS256), the same path the API accepts for Supabase tokens. Never use in production.
"""

import os
import time
import uuid

import jwt

secret = os.environ["SUPABASE_JWT_SECRET"]
now = int(time.time())
for name in ("A", "B"):
    uid = str(uuid.uuid4())
    payload = {
        "sub": uid,
        "aud": "authenticated",
        "role": "authenticated",
        "email": f"phone-{name.lower()}@example.com",
        "iat": now,
        "exp": now + 3600,
    }
    print(f"PULSE_LIVE_TOKEN_{name}={jwt.encode(payload, secret, algorithm='HS256')}")
