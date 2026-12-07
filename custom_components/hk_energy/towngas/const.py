"""Constants for the TownGas integration."""

DOMAIN = "towngas"

CONF_USERNAME = "username"
CONF_PASSWORD = "password"
CONF_TIMEOUT = "timeout"
CONF_EMAIL = "email"

DEFAULT_NAME = "TownGas"
DEFAULT_TIMEOUT = 30

# The e-service session dies after 20 minutes and does not slide on its own.
# `GET /Common/RefreshCookies` renews it, but measured behaviour is that it only
# renews once the remaining life is low (a call with ~15 min left returns
# "success" and changes nothing; a call with ~10 min left pushes it back to a
# full 20). So the poll has to be frequent enough that some call lands inside
# that window — 5 minutes means two or three chances per session.
KEEPALIVE_MINUTES = 5

# Gas use is published monthly; there is no reason to ask for it more often than
# this. The keep-alive is what runs frequently, not the data read.
DATA_INTERVAL_HOURS = 6

ATTRIBUTION = "資料來源：香港中華煤氣 TownGas eService"
MANUFACTURER = "香港中華煤氣有限公司 (TownGas)"
