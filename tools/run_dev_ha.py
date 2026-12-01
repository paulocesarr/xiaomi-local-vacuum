#!/usr/bin/env python3
"""Start the throwaway Home Assistant: .venv-ha/bin/python tools/run_dev_ha.py -c dev-config

macOS aborts the whole process when a program without a Bluetooth usage description touches
CoreBluetooth, and Home Assistant does that on its own at startup. This launcher refuses to set
up the "bluetooth" integration, which this project does not need. For local development only.
"""

import sys

from homeassistant import setup
from homeassistant.__main__ import main

BLOCKED = {"bluetooth"}
_original = setup._async_setup_component


async def _setup_unless_blocked(hass, domain, config):
    if domain in BLOCKED:
        print(f"dev launcher: not setting up '{domain}'", flush=True)
        return False
    return await _original(hass, domain, config)


setup._async_setup_component = _setup_unless_blocked

if __name__ == "__main__":
    sys.exit(main())
