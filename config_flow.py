"""Config flow for Sinilink Amplifier integration."""
import logging
import asyncio
from typing import Any, Dict, Optional

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResult
from homeassistant.components.bluetooth import (
    async_discovered_service_info,
)

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

class SinilinkConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Sinilink Amplifier."""
    
    VERSION = 1
    CONNECTION_CLASS = config_entries.CONN_CLASS_LOCAL_PUSH
    
    def __init__(self) -> None:
        """Initialize the config flow."""
        self._discovered_devices = {}
        self._discovery_lock = asyncio.Lock()
    
    async def async_step_user(
        self, user_input: Optional[Dict[str, Any]] = None
    ) -> FlowResult:
        """Handle the initial step."""
        errors = {}
        
        if user_input is not None:
            # User has selected a device
            device_address = user_input.get("device")
            if device_address:
                # Check if we already have this device configured
                await self.async_set_unique_id(device_address)
                self._abort_if_unique_id_configured()
                
                # Create entry
                device_name = self._discovered_devices[device_address]["name"]
                return self.async_create_entry(
                    title=device_name,
                    data={"device_address": device_address}
                )
            else:
                errors["base"] = "no_device_selected"
        
        # Discover devices
        devices = await self._async_discover_devices()
        
        if not devices:
            return self.async_abort(reason="no_devices_found")
        
        # Build schema
        schema = vol.Schema({
            vol.Required("device"): vol.In(devices),
        })
        
        return self.async_show_form(
            step_id="user",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "count": str(len(devices)),
            }
        )
    
    async def _async_discover_devices(self) -> Dict[str, str]:
        """Discover Sinilink devices."""
        async with self._discovery_lock:
            devices = {}
            
            # Check already discovered devices
            for service_info in async_discovered_service_info(self.hass):
                if service_info.name and "Sinilink" in service_info.name:
                    device_name = f"{service_info.name} ({service_info.address})"
                    devices[service_info.address] = device_name
                    self._discovered_devices[service_info.address] = {
                        "name": service_info.name,
                        "address": service_info.address,
                        "rssi": service_info.rssi
                    }
            
            # Wait a bit for discovery
            await asyncio.sleep(2)
            
            # Check again
            for service_info in async_discovered_service_info(self.hass):
                if service_info.name and "Sinilink" in service_info.name:
                    device_name = f"{service_info.name} ({service_info.address})"
                    devices[service_info.address] = device_name
                    self._discovered_devices[service_info.address] = {
                        "name": service_info.name,
                        "address": service_info.address,
                        "rssi": service_info.rssi
                    }
            
            return devices

class SinilinkOptionsFlow(config_entries.OptionsFlow):
    """Handle Sinilink options."""
    
    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        """Initialize options flow."""
        self.config_entry = config_entry
    
    async def async_step_init(self, user_input=None):
        """Manage the options."""
        # В будущем можно добавить настройки здесь
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({}),
        )
