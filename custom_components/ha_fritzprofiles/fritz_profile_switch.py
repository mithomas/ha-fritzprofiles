"""Client library for AVM FRITZ!Box device access profiles.

Parses kids_userlist.lua and loads the whole list in one call.

Originally based on https://github.com/eifinger/fritz-switch-profiles by Florian
Pigorsch, Kevin Eifinger & contributors.
"""

from dataclasses import dataclass
import hashlib
import logging

import lxml.etree
import lxml.html
import requests

_LOGGER: logging.Logger = logging.getLogger(__package__)

INVALID_SID = "0000000000000000"
DATA_CELL_COLUMNS = 5


@dataclass
class FritzProfileDevice:
    """Data class for a single device."""

    id: str
    """Examples: landevice4711 or user4711"""

    name: str
    """Device name as listed in the FRITZ!Box web ui."""

    profile_id: str
    """Example: filtprof4627"""


class FritzProfileDeviceData:
    """Data class holding the complete set of device profile data."""

    devices: list[FritzProfileDevice]
    profiles_by_id: dict[str, str]

    def __init__(self, devices, profiles):
        self.devices = devices
        self.profiles_by_id = profiles


class FritzProfileSwitch:
    """Client class for device profile loading."""

    def __init__(self, url, user, password):
        self.url = url
        self.user = user
        self.sid = INVALID_SID
        self.password = password

    def load_device_profiles(self) -> FritzProfileDeviceData:
        """Performs login, loads all device profile data and performs logout."""
        self._login()
        devices, profiles = self._load_device_profiles()
        self._logout()
        return FritzProfileDeviceData(devices, profiles)

    def _load_device_profiles(self):
        devices = []
        profiles_by_id = {}

        html = lxml.html.fromstring(self._load_device_profile_rawdata())
        for row in html.xpath('//table[@id="uiDevices"]/tr'):
            cell = row.xpath("td")

            if not _is_data_cell(cell):
                continue

            name = cell[0].get("title")

            select = cell[3].xpath("select")
            if not select:
                select = cell[4].xpath("select")
            if not select:
                continue

            device_id = select[0].xpath("@name")[0].split(":")[1]
            profile = select[0].xpath("option[@selected]/@value")[0]

            if not profiles_by_id:  # profiles look the same for each device
                profiles_by_id = {
                    o.get("value"): o.text_content() for o in select[0].xpath("option")
                }
                _LOGGER.info("Loaded %d profiles", len(profiles_by_id))

            devices.append(
                FritzProfileDevice(id=device_id, name=name, profile_id=profile)
            )

        _LOGGER.info("Loaded %d devices", len(devices))
        return devices, profiles_by_id

    def _load_device_profile_rawdata(self):
        """Fetch and store device profiles."""
        _LOGGER.info("Loading device data")
        data = {
            "xhr": 1,
            "sid": self.sid,
            "cancel": "",
            "oldpage": "/internet/kids_userlist.lua",
        }
        url = self.url + "/data.lua"

        response = requests.post(url, data=data, allow_redirects=True, timeout=300)
        response.raise_for_status()
        return response.text

    def set_device_profile(self, device_id, profile_id):
        self._login()
        self._set_device_profile(device_id, profile_id)
        self._logout()

    def _set_device_profile(self, device_id, profile_id):
        """Update profiles on the FritzBox."""
        _LOGGER.info("Setting device %s to profile %s", device_id, profile_id)
        data = {
            "xhr": 1,
            "sid": self.sid,
            "apply": "",
            "oldpage": "/internet/kids_userlist.lua",
            "profile:" + device_id: profile_id,
        }
        response = requests.post(
            self.url + "/data.lua", data=data, allow_redirects=True, timeout=300
        )
        response.raise_for_status()

    def check_credentials(self) -> bool:
        self._login()

        if self.sid == INVALID_SID:
            return False

        self._logout()
        return True

    def _login(self):
        """Login and return session id."""
        sid, challenge = _get_sid_challenge(self.url + "/login_sid.lua?version=2")
        if sid == INVALID_SID:
            if challenge.startswith("2$"):
                response = _calculate_pbkdf2_response(challenge, self.password)
            else:
                response = _calculate_md5_response(challenge, self.password)
            url = (
                self.url
                + "/login_sid.lua?version=2&username="
                + self.user
                + "&response="
                + response
            )
            sid, challenge = _get_sid_challenge(url)
        if sid == INVALID_SID:
            raise PermissionError(
                f"Cannot login to {self.url} using the supplied credentials."
            )

        _LOGGER.info("Logged into %s as %s", self.url, self.user)
        self.sid = sid

    def _logout(self):
        """Update profiles on the FritzBox."""
        data = {
            "xhr": 1,
            "sid": self.sid,
            "security:command/logout=": 42,
        }
        response = requests.post(self.url, data=data, allow_redirects=True, timeout=30)
        response.raise_for_status()
        _LOGGER.info("Logged out")
        self.sid = INVALID_SID


def _calculate_pbkdf2_response(challenge: str, password: str) -> str:
    """Calculate response for a PBKDF2 (version 2) challenge."""
    challenge_parts = challenge.split("$")
    iter1 = int(challenge_parts[1])
    salt1 = bytes.fromhex(challenge_parts[2])
    iter2 = int(challenge_parts[3])
    salt2 = bytes.fromhex(challenge_parts[4])

    hash1 = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt1, iter1)
    hash2 = hashlib.pbkdf2_hmac("sha256", hash1, salt2, iter2)
    return f"{challenge_parts[4]}${hash2.hex()}"


def _calculate_md5_response(challenge: str, password: str) -> str:
    """Calculate response for a legacy MD5 (version 1) challenge."""
    md5 = hashlib.md5()
    md5.update(challenge.encode("utf-16le"))
    md5.update("-".encode("utf-16le"))
    md5.update(password.encode("utf-16le"))
    return challenge + "-" + md5.hexdigest()


def _get_sid_challenge(url):
    """Parse out sid and challenge from response of the login url."""
    response = requests.get(url, allow_redirects=True, timeout=30)
    data = lxml.etree.fromstring(response.content)  # pylint: disable=I1101
    sid = data.xpath("//SessionInfo/SID/text()")[0]
    challenge = data.xpath("//SessionInfo/Challenge/text()")[0]
    return sid, challenge


def _is_data_cell(cell) -> bool:
    """Checks whether the given cell is a device-profile data cell."""
    return cell and len(cell) == DATA_CELL_COLUMNS
