"""Constants for the BatteryWatch connector."""

from __future__ import annotations

import logging
from datetime import timedelta

DOMAIN = "batterywatch"
LOGGER = logging.getLogger(__package__)

# Keep in sync with manifest.json
CONNECTOR_VERSION = "0.4.0"
PLATFORM = "home_assistant"
SCHEMA_VERSION = 1

# The BatteryWatch cloud. Placeholder until the domain is decided (DECISIONS.md D08). Any other server is only
# allowed on the local network, in Home Assistant's advanced mode (see url.py) — never an arbitrary internet URL.
PRODUCTION_URL = "https://batterywatch.resolved-it.de"

# Config entry data
CONF_URL = "url"
CONF_TOKEN = "token"
CONF_CONNECTOR_ID = "connector_id"
CONF_SALT = "salt"

# Defaults until the server's config arrives (GET /connector/v1/config)
DEFAULT_HEARTBEAT = timedelta(minutes=15)
DEFAULT_BATCH = timedelta(minutes=5)
DEFAULT_MAX_EVENTS = 100
DEFAULT_MAX_DEVICES = 500

# A change that looks like a new warning goes out after this short delay instead of waiting for the batch
PROMPT_DELAY = timedelta(seconds=30)
# Crossing one of these percentages downwards is sent promptly: a little above the server's default low (20 %) and
# critical (10 %) thresholds. The server alone decides the status.
PROMPT_PERCENTAGES = (25, 12)
# Full inventory and state snapshot once a day, and after registry changes (debounced)
RECONCILE_INTERVAL = timedelta(hours=24)
REGISTRY_DEBOUNCE_SECONDS = 10

# Durable queue: bounded by count and age; the oldest events go first when full
QUEUE_MAX_EVENTS = 5000
QUEUE_MAX_AGE = timedelta(days=7)
STORAGE_VERSION = 1

# Retry backoff for network errors and 5xx: 30 s doubling up to 30 min, with jitter
BACKOFF_MIN_SECONDS = 30
BACKOFF_MAX_SECONDS = 1800

SLOT_MAIN = "main"
