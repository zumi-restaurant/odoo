"""Store one successful reading in Odoo every five minutes.

The IoT Box already polls the probe. Odoo.sh cannot open a connection into
the office network, and this post does not use a browser session. The box
calls the database it is already linked to.
"""

import json
import logging
import time
import urllib.error
import urllib.request

_logger = logging.getLogger(__name__)

JOURNAL_SECONDS = 300
_helpers_missing = False


def due_minute(now, last_minute):
    minute = int(now // JOURNAL_SECONDS)
    if last_minute == minute:
        return None
    return minute


def store_reading(payload, post, now=None, last_minute=None):
    """Return the minute that was stored. A failed post keeps the previous minute."""
    if payload.get("status") != "success":
        return last_minute
    minute = due_minute(time.time() if now is None else now, last_minute)
    if minute is None:
        return last_minute
    if post(payload):
        return minute
    return last_minute


def post_reading(payload, timeout=5):
    target = _odoo_target()
    if not target:
        _logger.warning("Thermometer journal has no Odoo server configured")
        return False
    url, identifier, token = target
    serial = payload.get("sensor_serial") or ""
    temperature = payload.get("result")
    if not serial or temperature is None:
        _logger.warning("Thermometer journal skipped an incomplete reading")
        return False
    body = json.dumps({
        "params": {
            "iot_box": {
                "identifier": identifier,
                "token": token,
                "mac": identifier,
            },
            "sensor_serial": serial,
            "temperature": temperature,
        },
    }).encode("utf-8")
    request = urllib.request.Request(
        url.rstrip("/") + "/iot/thermometer_reading",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except (OSError, urllib.error.URLError):
        _logger.warning("Could not store thermometer reading for %s", serial)
        return False
    try:
        data = json.loads(raw.decode("utf-8") or "null")
    except json.JSONDecodeError:
        _logger.warning("Thermometer journal reply was not JSON")
        return False
    if isinstance(data, dict) and data.get("error"):
        _logger.warning("Odoo rejected thermometer reading for %s", serial)
        return False
    result = data.get("result") if isinstance(data, dict) else data
    if not result:
        _logger.warning("Odoo did not store thermometer reading for %s", serial)
        return False
    return True


def _odoo_target():
    global _helpers_missing
    if _helpers_missing:
        return None
    try:
        from odoo.addons.iot_drivers.tools import helpers
    except ImportError:
        _helpers_missing = True
        return None
    if hasattr(helpers, "get_odoo_server_url"):
        url = helpers.get_odoo_server_url() or ""
    elif hasattr(helpers, "get_conf"):
        url = helpers.get_conf("remote_server") or ""
    else:
        url = ""
    if not url:
        return None
    identifier = helpers.get_identifier() if hasattr(helpers, "get_identifier") else ""
    token = helpers.get_token() if hasattr(helpers, "get_token") else ""
    if token in (None, False, "False"):
        token = ""
    return url, identifier or "", token
