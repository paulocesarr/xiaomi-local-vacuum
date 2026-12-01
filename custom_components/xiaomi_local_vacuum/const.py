"""Constants of the Home Assistant layer."""

DOMAIN = "xiaomi_local_vacuum"
MANUFACTURER = "Xiaomi"
DEVICE_NAME = "Xiaomi Robot Vacuum X20+"
UPDATE_INTERVAL_SECONDS = 30

# Config entry data keys. The account password is never asked for or stored.
CONF_SERVER = "server"
CONF_USER_ID = "user_id"
CONF_SSECURITY = "ssecurity"
CONF_SERVICE_TOKEN = "service_token"
# 2026-12-06: the robot model. Entries made before this existed are the c102gl.
CONF_MODEL = "model"
CONF_DID = "did"
CONF_LOCAL_IP = "local_ip"
CONF_DEVICE_TOKEN = "device_token"
