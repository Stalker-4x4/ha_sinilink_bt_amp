"""
Sinilink Amplifier Media Player для Home Assistant.
Исправленная версия с правильной поддержкой Config Flow.
"""

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Optional, List

from bleak_retry_connector import (
    BleakClientWithServiceCache,
    establish_connection,
)
from bleak.exc import BleakError
from homeassistant.components.media_player import (
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_ble_device_from_address,
    async_discovered_service_info,
    async_register_callback,
    BluetoothCallbackMatcher,
    BluetoothChange,
)
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import HomeAssistantType
from homeassistant.config_entries import ConfigEntry

from .const import (
    DOMAIN,
    WRITE_UUID,
    NOTIFY_UUID,
    VOLUME_MIN,
    VOLUME_MAX,
    VOLUME_STEP,
    CMD_SET_VOLUME,
    CMD_POWER_ON,
    CMD_POWER_OFF,
    CMD_MUTE_ON,
    CMD_MUTE_OFF,
    CMD_VOLUME_UP,
    CMD_VOLUME_DOWN,
    CMD_PLAY_PAUSE,
    CMD_NEXT_TRACK,
    CMD_PREV_TRACK,
    CMD_EQ_NORMAL,
    CMD_EQ_ROCK,
    CMD_EQ_POP,
    CMD_EQ_CLASSIC,
    CMD_EQ_JAZZ,
    CMD_EQ_COUNTRY,
    CMD_SOURCE_TF,
    CMD_SOURCE_USB,
    CMD_SOURCE_BT,
    CMD_SOURCE_SOUNDCARD,
    CMD_SOURCE_AUX,
    SOURCE_MAP,
    EQ_MAP,
    STATE_PLAYING,
    STATE_PAUSED,
    RECONNECT_INTERVAL,
    CONF_DEVICE_ADDRESS,
)

_LOGGER = logging.getLogger(__name__)

# Вспомогательные функции
def calculate_checksum(data: bytes) -> int:
    return sum(data) & 0xFF

def build_short_command(cmd_type: int) -> bytes:
    cmd = bytearray([0x7E, 0x05, cmd_type, 0x00])
    checksum = calculate_checksum(cmd)
    cmd.append(checksum)
    return bytes(cmd)

def build_volume_command(volume: int) -> bytes:
    volume = max(VOLUME_MIN, min(VOLUME_MAX, volume))
    cmd = bytearray([0x7E, 0x0F, 0x1D, volume])
    cmd.extend([0x00] * 10)
    checksum = calculate_checksum(cmd)
    cmd.append(checksum)
    return bytes(cmd)

def volume_to_level(volume_raw: int) -> float:
    if VOLUME_MAX == 0:
        return 0.0
    return max(0.0, min(1.0, float(volume_raw) / VOLUME_MAX))

def level_to_volume(level: float) -> int:
    return int(round(level * VOLUME_MAX))

# ========== CONFIG FLOW SETUP ==========
async def async_setup_entry(hass: HomeAssistantType, entry: ConfigEntry, async_add_entities):
    """Set up Sinilink amplifier from a config entry."""
    _LOGGER.info("Setting up Sinilink amplifier from config entry: %s", entry.entry_id)
    
    device_address = entry.data.get(CONF_DEVICE_ADDRESS)
    if not device_address:
        _LOGGER.error("Config entry %s has no device address", entry.entry_id)
        return False
    
    # Инициализируем структуру данных
    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN].setdefault("entities", {})
    
    @callback
    def _async_discovered_device(service_info: BluetoothServiceInfoBleak, change: BluetoothChange) -> None:
        """Handle discovered devices."""
        if not service_info.name or "Sinilink" not in service_info.name:
            return
            
        address = service_info.address
        name = service_info.name
        
        # Проверяем, соответствует ли устройство адресу из config entry
        if address != device_address:
            return  # Пропускаем другие устройства
        
        _LOGGER.info("Discovered configured Sinilink device: %s (%s)", name, address)
        
        existing_entities = hass.data[DOMAIN]["entities"]
        if address in existing_entities:
            entity = existing_entities[address]
            entity.update_service_info(service_info)
            _LOGGER.debug("Entity for %s already exists, updated", address)
            return
        
        # Создаем новую сущность
        entity = SinilinkMediaPlayer(hass, service_info, entry)
        
        # Сохраняем ссылку
        existing_entities[address] = entity
        
        # Добавляем в HA
        async_add_entities([entity])
        _LOGGER.info("Created new entity for %s", address)
    
    # Регистрируем Bluetooth callback для этого устройства
    try:
        # Используем более широкий матчинг, чтобы найти устройство
        unsub = async_register_callback(
            hass,
            _async_discovered_device,
            BluetoothCallbackMatcher(local_name="Sinilink-APP"),
            BluetoothChange.ADVERTISEMENT,
        )
        
        # Сохраняем функцию отписки
        hass.data[DOMAIN].setdefault("unsubs", {})[entry.entry_id] = unsub
        
        # Проверяем уже обнаруженные устройства
        _LOGGER.debug("Checking already discovered devices for config entry %s...", entry.entry_id)
        for service_info in async_discovered_service_info(hass):
            if service_info.name and "Sinilink" in service_info.name and service_info.address == device_address:
                _async_discovered_device(service_info, BluetoothChange.ADVERTISEMENT)
                break
                
    except RuntimeError as e:
        if "BluetoothManager has not been set" in str(e):
            _LOGGER.warning("Bluetooth manager not initialized yet for config entry %s, will retry later", entry.entry_id)
            # Планируем повторную попытку
            async def retry_setup(now):
                await async_setup_entry(hass, entry, async_add_entities)
            
            async_track_time_interval(hass, retry_setup, timedelta(seconds=10))
            return False
        raise
    
    return True

async def async_unload_entry(hass: HomeAssistantType, entry: ConfigEntry):
    """Unload config entry and clean up."""
    _LOGGER.info("Unloading config entry %s", entry.entry_id)
    
    # Убираем callback Bluetooth
    if DOMAIN in hass.data and "unsubs" in hass.data[DOMAIN]:
        unsubs = hass.data[DOMAIN]["unsubs"]
        if entry.entry_id in unsubs:
            unsubs[entry.entry_id]()
            del unsubs[entry.entry_id]
    
    # Убираем сущности
    if DOMAIN in hass.data and "entities" in hass.data[DOMAIN]:
        entities = hass.data[DOMAIN]["entities"]
        device_address = entry.data.get(CONF_DEVICE_ADDRESS)
        if device_address in entities:
            del entities[device_address]
    
    return True

class SinilinkMediaPlayer(MediaPlayerEntity):
    """Representation of a Sinilink Amplifier."""

    def __init__(self, hass: HomeAssistantType, service_info: BluetoothServiceInfoBleak, config_entry: ConfigEntry):
        """Initialize the media player."""
        self.hass = hass
        self._config_entry = config_entry
        self._service_info = service_info
        self._address = service_info.address
        self._name = service_info.name or f"Sinilink {self._address[-6:]}"
        self._rssi = service_info.rssi
        
        # Уникальный ID на основе config entry
        self._attr_unique_id = f"{config_entry.entry_id}_{self._address}"

        # BLE connection
        self._client: Optional[BleakClientWithServiceCache] = None
        self._connect_lock = asyncio.Lock()
        self._is_connecting = False
        self._reconnect_task: Optional[asyncio.Task] = None

        # Device state
        self._available = False
        self._attr_state = MediaPlayerState.OFF
        self._volume_level = 0.5
        self._is_volume_muted = False
        self._source = "BT"
        self._source_list = list(SOURCE_MAP.keys())
        self._sound_mode = "Normal"
        self._sound_mode_list = list(EQ_MAP.keys())
        self._media_title = ""

        # Connection tracking
        self._last_seen = datetime.now()
        self._connect_attempts = 0
        self._max_connect_attempts = 3

        # Supported features
        self._attr_supported_features = (
            MediaPlayerEntityFeature.VOLUME_SET
            | MediaPlayerEntityFeature.VOLUME_MUTE
            | MediaPlayerEntityFeature.VOLUME_STEP
            | MediaPlayerEntityFeature.TURN_ON
            | MediaPlayerEntityFeature.TURN_OFF
            | MediaPlayerEntityFeature.SELECT_SOURCE
            | MediaPlayerEntityFeature.SELECT_SOUND_MODE
            | MediaPlayerEntityFeature.PLAY
            | MediaPlayerEntityFeature.PAUSE
            | MediaPlayerEntityFeature.NEXT_TRACK
            | MediaPlayerEntityFeature.PREVIOUS_TRACK
        )

        # Device info (КЛЮЧЕВОЕ для отображения как устройства!)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._address)},
            name=self._name,
            manufacturer="Sinilink",
            model="Bluetooth Amplifier",
            connections={("bluetooth", self._address)},
        )
        
        # Связываем с config entry
        self._attr_config_entry_id = config_entry.entry_id

        _LOGGER.info("Initialized Sinilink Media Player: %s (%s)", self._name, self._address)

    async def async_added_to_hass(self):
        """Run when entity is added to hass."""
        await super().async_added_to_hass()
        
        # Schedule initial connection attempt
        self._reconnect_task = asyncio.create_task(self._ensure_connected())
        
        # Schedule periodic availability checks
        self.async_on_remove(
            async_track_time_interval(
                self.hass,
                self._check_availability,
                timedelta(seconds=RECONNECT_INTERVAL * 3),
            )
        )
        
        _LOGGER.debug("Entity %s added to Home Assistant", self._name)

    async def async_will_remove_from_hass(self):
        """Run when entity will be removed from hass."""
        if self._reconnect_task:
            self._reconnect_task.cancel()
            try:
                await self._reconnect_task
            except asyncio.CancelledError:
                pass
        
        await self._disconnect()
        
        # Remove from entities dict
        if DOMAIN in self.hass.data and "entities" in self.hass.data[DOMAIN]:
            entities = self.hass.data[DOMAIN]["entities"]
            if self._address in entities:
                del entities[self._address]
        
        _LOGGER.debug("Entity %s being removed from Home Assistant", self._name)

    async def _ensure_connected(self, retry_count: int = 0):
        """Ensure BLE connection is established."""
        if self._connect_lock.locked():
            _LOGGER.debug("%s: Connection already in progress", self._name)
            return

        async with self._connect_lock:
            if self._client and self._client.is_connected:
                self._available = True
                return

            self._is_connecting = True
            self._connect_attempts = retry_count + 1

            try:
                _LOGGER.debug("%s: Attempting connection (attempt %d/%d)", 
                            self._name, self._connect_attempts, self._max_connect_attempts)
                
                # Get BLEDevice through HA scanner
                ble_device = async_ble_device_from_address(self.hass, self._address, True)
                if not ble_device:
                    _LOGGER.warning("%s: Device not found in Bluetooth scanner", self._name)
                    raise BleakError("Device not found in scanner")

                # Use establish_connection for reliable connection
                self._client = await establish_connection(
                    BleakClientWithServiceCache,
                    ble_device,
                    self._name,
                    self._disconnected_callback,
                    use_services_cache=True,
                    ble_device_callback=lambda: async_ble_device_from_address(self.hass, self._address, True),
                )

                # Subscribe to notifications
                await self._client.start_notify(NOTIFY_UUID, self._handle_notification)

                # Update state
                self._available = True
                self._attr_state = MediaPlayerState.ON
                self._last_seen = datetime.now()
                self._is_connecting = False
                self._connect_attempts = 0

                _LOGGER.info("%s: Successfully connected", self._name)
                self.async_write_ha_state()

                # Request current status
                await self._request_status()

            except Exception as e:
                self._is_connecting = False
                self._available = False
                self._attr_state = MediaPlayerState.OFF
                
                error_msg = str(e)
                _LOGGER.error("%s: Connection error: %s", self._name, error_msg)
                self.async_write_ha_state()

                # Schedule retry
                if retry_count < self._max_connect_attempts - 1:
                    delay = RECONNECT_INTERVAL * (retry_count + 1)
                    _LOGGER.debug("%s: Retrying in %d seconds", self._name, delay)
                    await asyncio.sleep(delay)
                    self._reconnect_task = asyncio.create_task(
                        self._ensure_connected(retry_count + 1)
                    )
                else:
                    _LOGGER.warning("%s: Maximum connection attempts exceeded", self._name)

    def _disconnected_callback(self, client: BleakClientWithServiceCache) -> None:
        """Handle disconnection."""
        _LOGGER.warning("%s: Disconnected", self._name)
        self._available = False
        self._attr_state = MediaPlayerState.OFF
        self._client = None
        
        # Schedule reconnection
        if not self._reconnect_task or self._reconnect_task.done():
            self._reconnect_task = asyncio.create_task(self._ensure_connected())
        
        self.async_write_ha_state()

    async def _disconnect(self):
        """Disconnect from device."""
        if self._client:
            try:
                if self._client.is_connected:
                    await self._client.stop_notify(NOTIFY_UUID)
                    await self._client.disconnect()
                    _LOGGER.debug("%s: Disconnected", self._name)
            except Exception as e:
                _LOGGER.debug("%s: Error disconnecting: %s", self._name, e)
            finally:
                self._client = None
                self._available = False
                self.async_write_ha_state()

    async def _check_availability(self, now=None):
        """Periodically check device availability."""
        # Check if device is visible in Bluetooth scanner
        ble_device = async_ble_device_from_address(self.hass, self._address, False)
        
        if ble_device:
            self._last_seen = datetime.now()
            
            # If not connected but device is in range
            if not self._available and not self._is_connecting:
                _LOGGER.debug("%s: Device detected, attempting connection", self._name)
                self._reconnect_task = asyncio.create_task(self._ensure_connected())
        else:
            # Device not detected
            time_since_seen = (datetime.now() - self._last_seen).total_seconds()
            if time_since_seen > 300:  # 5 minutes
                self._available = False
                self._attr_state = MediaPlayerState.OFF
                await self._disconnect()
                self.async_write_ha_state()

    async def _request_status(self):
        """Request current status from device."""
        if not self._client or not self._client.is_connected:
            return

        try:
            # Send command to get volume status
            current_volume = level_to_volume(self._volume_level)
            cmd = build_volume_command(current_volume)
            await self._client.write_gatt_char(WRITE_UUID, cmd, response=True)
            _LOGGER.debug("%s: Status request sent", self._name)
        except Exception as e:
            _LOGGER.error("%s: Error requesting status: %s", self._name, e)

    def _handle_notification(self, sender: str, data: bytearray) -> None:
        """Handle incoming notifications."""
        _LOGGER.debug("%s: Received notification: %s", self._name, data.hex())
        
        # Parse notification according to protocol
        self._parse_notification(data)
        self.async_write_ha_state()

    def _parse_notification(self, data: bytearray) -> None:
        """Parse notification data according to Sinilink protocol."""
        if len(data) < 5 or data[0] != 0x7E:
            _LOGGER.warning("%s: Invalid notification format: %s", self._name, data.hex())
            return

        # Volume notification: 0x7E 0x10 0x1F 0x01
        if data[1] == 0x10 and data[3] == 0x01 and len(data) > 5:
            volume_raw = data[5]
            if volume_raw <= 31:
                self._volume_level = volume_to_level(volume_raw)
            elif volume_raw <= 100:
                volume_normalized = int((volume_raw / 100.0) * VOLUME_MAX)
                self._volume_level = volume_to_level(volume_normalized)
            else:
                self._volume_level = volume_to_level(volume_raw)
                
            _LOGGER.debug("%s: Volume updated: raw=%d, level=%.2f", 
                         self._name, volume_raw, self._volume_level)

        # Volume and source notification: 0x7E 0x1F/0x0F ... 0x02
        elif data[1] in (0x0F, 0x1F) and len(data) > 6 and data[5] == 0x02:
            # Volume
            volume_raw = data[6]
            if volume_raw <= 31:
                self._volume_level = volume_to_level(volume_raw)
            elif volume_raw <= 100:
                volume_normalized = int((volume_raw / 100.0) * VOLUME_MAX)
                self._volume_level = volume_to_level(volume_normalized)
            else:
                self._volume_level = volume_to_level(volume_raw)
            
            # Source from data[4]
            source_code = data[4]
            if source_code == CMD_SOURCE_AUX:
                self._source = "AUX"
            elif source_code == CMD_SOURCE_BT:
                self._source = "BT"
            elif source_code == CMD_SOURCE_USB:
                self._source = "USB"
            elif source_code == CMD_SOURCE_TF:
                self._source = "TF"
            elif source_code == CMD_SOURCE_SOUNDCARD:
                self._source = "SoundCard"
            
            _LOGGER.debug("%s: Source: %s, Volume: raw=%d, level=%.2f", 
                         self._name, self._source, volume_raw, self._volume_level)

        # Input switch notifications
        elif len(data) >= 7:
            # AUX: 7E0F691C1601... or 7E0F691C1602...
            if data[2] == 0x69 and data[3] == 0x1C:
                if data[5] in (0x01, 0x02):
                    self._source = "AUX"
                    _LOGGER.debug("%s: Switched to AUX", self._name)
            
            # BT: 7E0FF1531402... or 7E0FF1531401...
            elif data[2] == 0xF1 and data[3] == 0x53:
                if data[5] in (0x01, 0x02):
                    self._source = "BT"
                    _LOGGER.debug("%s: Switched to BT", self._name)
            
            # EQ POP: 7E0F5D1C1602...
            elif data[2] == 0x5D and data[3] == 0x1C:
                self._sound_mode = "Pop"
                _LOGGER.debug("%s: EQ set to Pop", self._name)
            
            # EQ ROCK: 7E0FA2A91602...
            elif data[2] == 0xA2 and data[3] == 0xA9:
                self._sound_mode = "Rock"
                _LOGGER.debug("%s: EQ set to Rock", self._name)
                
            # Check for other EQ modes
            elif data[2] == CMD_EQ_NORMAL:
                self._sound_mode = "Normal"
            elif data[2] == CMD_EQ_CLASSIC:
                self._sound_mode = "Classic"
            elif data[2] == CMD_EQ_JAZZ:
                self._sound_mode = "Jazz"
            elif data[2] == CMD_EQ_COUNTRY:
                self._sound_mode = "Country"

        # Update last interaction time
        self._last_seen = datetime.now()

    def update_service_info(self, service_info: BluetoothServiceInfoBleak) -> None:
        """Update device service info when rediscovered."""
        self._service_info = service_info
        self._rssi = service_info.rssi
        self._last_seen = datetime.now()
        
        if not self._available and not self._is_connecting:
            _LOGGER.debug("%s: Device rediscovered, attempting to connect", self._name)
            if not self._reconnect_task or self._reconnect_task.done():
                self._reconnect_task = asyncio.create_task(self._ensure_connected())

    async def _send_short_command(self, cmd_type: int) -> bool:
        """Send short command (5 bytes) to device."""
        if not self._client or not self._client.is_connected:
            _LOGGER.debug("%s: No connection, trying to connect", self._name)
            await self._ensure_connected()
            
            await asyncio.sleep(1)
            
            if not self._client or not self._client.is_connected:
                _LOGGER.warning("%s: Failed to connect for command", self._name)
                return False

        try:
            cmd = build_short_command(cmd_type)
            _LOGGER.debug("%s: Sending short command: %s", self._name, cmd.hex())
            
            await self._client.write_gatt_char(WRITE_UUID, cmd, response=True)
            return True
            
        except Exception as e:
            _LOGGER.error("%s: Command error: %s", self._name, e)
            self._available = False
            self.async_write_ha_state()
            return False

    async def _send_volume_command(self, volume: int) -> bool:
        """Send volume command (15 bytes) to device."""
        if not self._client or not self._client.is_connected:
            _LOGGER.debug("%s: No connection, trying to connect", self._name)
            await self._ensure_connected()
            
            await asyncio.sleep(1)
            
            if not self._client or not self._client.is_connected:
                _LOGGER.warning("%s: Failed to connect for volume command", self._name)
                return False

        try:
            cmd = build_volume_command(volume)
            _LOGGER.debug("%s: Sending volume command: %s", self._name, cmd.hex())
            
            await self._client.write_gatt_char(WRITE_UUID, cmd, response=True)
            return True
            
        except Exception as e:
            _LOGGER.error("%s: Volume command error: %s", self._name, e)
            self._available = False
            self.async_write_ha_state()
            return False

    # ========== PROPERTIES ==========
    @property
    def name(self) -> str:
        return self._name

    @property
    def state(self) -> MediaPlayerState:
        if not self._available:
            return MediaPlayerState.OFF
        return self._attr_state

    @property
    def available(self) -> bool:
        return self._available

    @property
    def volume_level(self) -> Optional[float]:
        return self._volume_level

    @property
    def is_volume_muted(self) -> bool:
        return self._is_volume_muted

    @property
    def source(self) -> Optional[str]:
        return self._source

    @property
    def source_list(self) -> Optional[List[str]]:
        return self._source_list

    @property
    def sound_mode(self) -> Optional[str]:
        return self._sound_mode

    @property
    def sound_mode_list(self) -> Optional[List[str]]:
        return self._sound_mode_list

    @property
    def media_title(self) -> Optional[str]:
        return self._media_title

    # ========== CONTROL METHODS ==========
    async def async_turn_on(self) -> None:
        if await self._send_short_command(CMD_POWER_ON):
            self._attr_state = MediaPlayerState.ON
            self.async_write_ha_state()

    async def async_turn_off(self) -> None:
        if await self._send_short_command(CMD_POWER_OFF):
            self._attr_state = MediaPlayerState.OFF
            self.async_write_ha_state()

    async def async_mute_volume(self, mute: bool) -> None:
        cmd = CMD_MUTE_ON if mute else CMD_MUTE_OFF
        if await self._send_short_command(cmd):
            self._is_volume_muted = mute
            self.async_write_ha_state()

    async def async_set_volume_level(self, volume: float) -> None:
        volume_raw = level_to_volume(volume)
        volume_raw = max(VOLUME_MIN, min(VOLUME_MAX, volume_raw))
        
        if await self._send_volume_command(volume_raw):
            self._volume_level = volume_to_level(volume_raw)
            self.async_write_ha_state()

    async def async_volume_up(self) -> None:
        current_volume = level_to_volume(self._volume_level)
        new_volume = min(VOLUME_MAX, current_volume + VOLUME_STEP)
        
        if await self._send_volume_command(new_volume):
            self._volume_level = volume_to_level(new_volume)
            self.async_write_ha_state()

    async def async_volume_down(self) -> None:
        current_volume = level_to_volume(self._volume_level)
        new_volume = max(VOLUME_MIN, current_volume - VOLUME_STEP)
        
        if await self._send_volume_command(new_volume):
            self._volume_level = volume_to_level(new_volume)
            self.async_write_ha_state()

    async def async_select_source(self, source: str) -> None:
        if source not in SOURCE_MAP:
            _LOGGER.error("%s: Unknown source: %s", self._name, source)
            return
        
        cmd = SOURCE_MAP[source]
        if await self._send_short_command(cmd):
            self._source = source
            self.async_write_ha_state()

    async def async_select_sound_mode(self, sound_mode: str) -> None:
        if sound_mode not in EQ_MAP:
            _LOGGER.error("%s: Unknown sound mode: %s", self._name, sound_mode)
            return
        
        cmd = EQ_MAP[sound_mode]
        if await self._send_short_command(cmd):
            self._sound_mode = sound_mode
            self.async_write_ha_state()

    async def async_media_play(self) -> None:
        if await self._send_short_command(CMD_PLAY_PAUSE):
            self._attr_state = MediaPlayerState.PLAYING
            self.async_write_ha_state()

    async def async_media_pause(self) -> None:
        if await self._send_short_command(CMD_PLAY_PAUSE):
            self._attr_state = MediaPlayerState.PAUSED
            self.async_write_ha_state()

    async def async_media_stop(self) -> None:
        await self.async_media_pause()

    async def async_media_next_track(self) -> None:
        await self._send_short_command(CMD_NEXT_TRACK)
        self.async_write_ha_state()

    async def async_media_previous_track(self) -> None:
        await self._send_short_command(CMD_PREV_TRACK)
        self.async_write_ha_state()

    async def async_play_media(self, media_type: str, media_id: str, **kwargs) -> None:
        _LOGGER.debug("%s: Play media: type=%s, id=%s", 
                     self._name, media_type, media_id)
        
        self._media_title = media_id
        self._attr_state = MediaPlayerState.PLAYING
        self.async_write_ha_state()

    async def async_update(self) -> None:
        """Update entity state."""
        if self._available and self._client and self._client.is_connected:
            pass
