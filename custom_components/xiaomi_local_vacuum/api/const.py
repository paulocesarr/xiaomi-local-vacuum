"""Constants shared by every robot model. What differs per model lives in api/profiles.json."""

# 2026-12-06: the model the first versions supported. Config entries made before models were
# stored have no model and are this one. Everything else about a model is in its profile.
MODEL = "xiaomi.vacuum.c102gl"
SERVERS = ("cn", "de", "us", "ru", "tw", "sg", "in", "i2")

# Robots limit how many properties fit in one request.
PROPERTIES_PER_REQUEST = 12
