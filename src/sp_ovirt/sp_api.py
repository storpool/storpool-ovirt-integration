"""Thin StorPool API client"""

# SPDX-FileCopyrightText: 2025 StorPool <support@storpool.com>
# SPDX-License-Identifier: Apache-2.0

import configparser
import errno
import http.client
import json
import logging
import logging.handlers
import os
import pathlib
import platform
import socket
import time
from typing import Any, Dict, Optional, Union

LOG = logging.getLogger(__name__)

DEV_STORPOOL = pathlib.Path("/dev/storpool")
DEV_STORPOOL_BYID = pathlib.Path("/dev/storpool-byid")
SP_OURID = "SP_OURID"


STORPOOL_CONF_DEFAULTS = {
    "SP_API_HTTP_HOST": "127.0.0.1",
    "SP_API_HTTP_PORT": "81",
}


ENV_OVERRIDE = ["SP_AUTH_TOKEN", "SP_API_HTTP_HOST", "SP_API_HTTP_PORT"]


def setup_logging(file_log: Optional[str] = None) -> None:
    """Enable logging through syslog and optionally a file"""
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG)
    root_logger.addHandler(logging.handlers.SysLogHandler(address="/dev/log"))
    if file_log:
        file_handler = logging.FileHandler(file_log)
        file_handler.setLevel(logging.DEBUG)
        formatter = logging.Formatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")
        file_handler.setFormatter(formatter)
        root_logger.addHandler(file_handler)


def get_conf(section: Optional[str] = None, use_env: bool = True) -> Dict[str, str]:
    """Load the StorPool configuration from files and the environment."""
    config_path = pathlib.Path("/etc/storpool.conf")
    config_dir_path = pathlib.Path("/etc/storpool.conf.d")

    def _read_with_unnamed(a_parser: configparser.ConfigParser, file: pathlib.Path) -> None:
        with open(file, encoding="UTF-8") as stream:
            a_parser.read_string("[UNNAMED_SECTION]\n" + stream.read())

    def _get_env_overrides() -> Dict[str, str]:
        overrides: Dict[str, str] = {}
        for override in ENV_OVERRIDE:
            value = os.environ.get(override)
            if value is not None:
                overrides[override] = value
        return overrides

    parser = configparser.ConfigParser(strict=False, allow_no_value=True)
    setattr(parser, "optionxform", str)

    if config_path.is_file():
        _read_with_unnamed(parser, config_path)

    if config_dir_path.is_dir():
        for path in sorted(config_dir_path.iterdir()):
            path_str = str(path)
            if path.is_file() and path_str.endswith(".conf") and not path_str.startswith("."):
                _read_with_unnamed(parser, path)

    if section is None:
        section = platform.node()

    conf = dict(STORPOOL_CONF_DEFAULTS)
    for sect in ["UNNAMED_SECTION", section]:
        if parser.has_section(sect):
            conf.update(dict(parser[sect]))

    if use_env:
        conf.update(_get_env_overrides())

    return conf


def get_my_client_id(conf: Optional[Dict[str, str]] = None) -> int:
    """Obtain SP_OURID for the local host"""
    if not conf:
        my_host = platform.node()
        conf = get_conf(my_host)
    my_client_id = conf.get(SP_OURID)
    if not my_client_id:
        raise RuntimeError(f"Failed to lookup {SP_OURID} for the local host")
    return int(my_client_id)


class StorPoolAPIError(BaseException):
    """Borrowed from `storpool.spapi`"""

    message = "HTTP: %(status)s, %(name)s: %(desc)s"

    def __init__(self, status: int, json_data: Dict[str, Any]):
        self.status = status
        self.json = json_data
        self.name = json_data["error"].get("name", "<Missing error name>")
        self.desc = json_data["error"].get("descr", "<Missing error description>")
        self.transient = json_data["error"].get("transient", False)

        super().__init__(self.message % vars(self))


class StorPoolAPI:
    """A subset of the Python package `storpool` for a StorPool API client."""

    def __init__(
        self,
        host: str,
        port: int,
        auth: str,
        timeout: int = 300,
        transient_retries: int = 5,
    ):  # pylint: disable=too-many-positional-arguments,too-many-arguments
        self.url = f"{host}:{port}"
        self.auth_header = {"Authorization": f"Storpool v1:{auth}"}
        self.timeout = timeout
        self.transient_retries = transient_retries

    def _api_call(self, method: str, path: str, body: Any = None) -> Any:
        retry = 0
        last_error: Optional[BaseException] = None
        while True:
            connection = None
            try:
                connection = http.client.HTTPConnection(self.url, timeout=self.timeout)
                if body:
                    body = json.dumps(body)
                connection.request(method, path, body, self.auth_header)
                response = connection.getresponse()
                status, jres = response.status, json.load(response)

                if status == http.client.OK and "error" not in jres:
                    return jres["data"]

                last_error = StorPoolAPIError(status, jres)
                if not jres["error"].get("transient", False):
                    raise last_error
            except (socket.error, http.client.HTTPException) as err:
                if not (
                    isinstance(err, http.client.HTTPException)
                    or getattr(err, "errno") in (errno.ECONNREFUSED, errno.ECONNRESET)
                ):
                    raise
                last_error = err
            finally:
                if connection:
                    connection.close()

            if retry >= self.transient_retries:
                raise last_error

            time.sleep(2**retry)
            retry += 1

    def disks_list(self) -> Any:
        """DisksList"""
        return self._api_call("GET", "/ctrl/1.0/DisksList")

    def volume_templates_list(self) -> Any:
        """VolumeTemplatesList"""
        return self._api_call("GET", "/ctrl/1.0/VolumeTemplatesList")

    def volumes_reassign(self, data: Any) -> Any:
        """VolumesReassign"""
        self._api_call("POST", "/ctrl/1.0/MultiCluster/VolumesReassign", data)

    def volumes_reassign_wait(self, data: Any) -> Any:
        """VolumesReassignWait"""
        self._api_call("POST", "/ctrl/1.0/MultiCluster/VolumesReassignWait", data)

    def volume(self, volume: str) -> Any:
        """MultiCluster/Volume/:volume"""
        return self._api_call("GET", f"/ctrl/1.0/MultiCluster/Volume/{volume}")

    def volume_create(self, data: Any) -> Any:
        """VolumeCreate"""
        return self._api_call("POST", "/ctrl/1.0/MultiCluster/VolumeCreate", data)

    def volume_get_info(self, volume: str) -> Any:
        """VolumeGetInfo/:volume"""
        return self._api_call("GET", f"/ctrl/1.0/MultiCluster/VolumeGetInfo/{volume}")

    def volume_update(self, volume: str, data: Any) -> Any:
        """VolumeUpdate/:volume"""
        self._api_call("POST", f"/ctrl/1.0/MultiCluster/VolumeUpdate/{volume}", data)

    def volume_revert(self, volume: str, data: Any) -> Any:
        """VolumeRevert/:volume"""
        self._api_call("POST", f"/ctrl/1.0/MultiCluster/VolumeRevert/{volume}", data)

    def volume_delete(self, volume: str) -> Any:
        """VolumeDelete/:volume"""
        self._api_call("POST", f"/ctrl/1.0/MultiCluster/VolumeDelete/{volume}")

    def volumes_list(self) -> Any:
        """VolumeList/:volume"""
        return self._api_call("GET", "/ctrl/1.0/MultiCluster/VolumesList")

    def snapshot_create(self, volume: str, data: Any) -> Any:
        """VolumeSnapshot/:volume"""
        return self._api_call("POST", f"/ctrl/1.0/MultiCluster/VolumeSnapshot/{volume}", data)

    def snapshot_update(self, snapshot: str, data: Any) -> Any:
        """SnapshotUpdate/:snapshot"""
        self._api_call("POST", f"/ctrl/1.0/SnapshotUpdate/{snapshot}", data)

    def snapshot_delete(self, snapshot: Any) -> Any:
        """SnapshotDelete/:snapshot"""
        self._api_call("POST", f"/ctrl/1.0/MultiCluster/SnapshotDelete/{snapshot}")

    def attachments_list(self) -> Any:
        """AttachmentsList"""
        return self._api_call("GET", "/ctrl/1.0/MultiCluster/AttachmentsList")


def get_storpool_api(driver: Optional[Union[str, Dict[str, str]]] = None) -> StorPoolAPI:
    """Try to load config (env or conf) and create a StorPoolAPI instance"""
    conf = get_conf()
    if driver is not None:
        if isinstance(driver, str):
            try:
                driver_params = json.loads(driver)
            except json.JSONDecodeError as e:
                raise RuntimeError(f"Invalid driver JSON: {e}") from e
        elif isinstance(driver, dict):
            driver_params = driver
        else:
            raise RuntimeError("Driver must be a JSON string or a dictionary")
        for k, v in driver_params.items():
            conf[k.upper()] = str(v)
    api = StorPoolAPI(
        host=conf["SP_API_HTTP_HOST"],
        port=int(conf["SP_API_HTTP_PORT"]),
        auth=conf.get("SP_AUTH_TOKEN", ""),
    )
    return api
