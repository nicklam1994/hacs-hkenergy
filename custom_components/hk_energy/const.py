"""Constants for the HK Energy integration.

One integration, two utilities. The integration domain is `hk_energy`; each
utility gets its own config entry, so a broken CLP token cannot take TownGas down
with it, and each keeps its own device and entity set.
"""

DOMAIN = "hk_energy"

# Selector values stored in entry.data["service"]
SERVICE_CLP = "clp"
SERVICE_TOWNGAS = "towngas"
SERVICES = (SERVICE_CLP, SERVICE_TOWNGAS)

CONF_SERVICE = "service"

# Shared credentials keys. CLP stores tokens, TownGas stores cookies, but the
# config flow uses the same names so the entity code does not care which.
CONF_ACCOUNT = "account"
CONF_PASSWORD = "password"
# Tick box on the TownGas account form: keep username + password in the entry
# so the next re-authentication is prefilled.
CONF_REMEMBER = "remember_credentials"
CONF_COOKIES = "cookies"
CONF_ACCESS_TOKEN = "access_token"
CONF_REFRESH_TOKEN = "refresh_token"
CONF_COMBINED_TOKENS = "combined_tokens"

SERVICE_TITLES = {
    SERVICE_CLP: "CLP (中電)",
    SERVICE_TOWNGAS: "TownGas (中華煤氣)",
}
