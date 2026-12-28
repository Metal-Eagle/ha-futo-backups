"""Constants for FUTO Backups."""

DOMAIN = "futo_backup"

CONF_REPOSITORY = "repository_id"
CONF_KEY = "recovery_key"
CONF_TOKEN_ID = "token_id"
# Set when the token may also report backups; tokens from before 0.3.0 may not.
CONF_CAN_REPORT = "can_report"

API_URL = "https://backups.futo.cloud/api"

# The official restic release, checked against these hashes from its SHA256SUMS file.
RESTIC_VERSION = "0.20.0"
RESTIC_SHA256 = {
    "amd64": "0ccd9fa7885074a24603b051e01bf9bd8b5e45d6a1791e9d9887e9e9372107f7",
    "arm64": "1188daded239bccb5952a01d2ad33e77a0d3dc34f9d9fc1e7fdda618d44938ef",
}
