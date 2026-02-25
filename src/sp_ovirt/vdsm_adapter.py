"""StorPool adapter for VDSM managedvolume-helper"""

# SPDX-FileCopyrightText: 2025 StorPool <support@storpool.com>
# SPDX-License-Identifier: Apache-2.0

import argparse
import json
import logging
import platform
import sys
from typing import Any

from sp_ovirt import log_util
from sp_ovirt import sp_api

DEBUG_LOGFILE = "/var/log/vdsm/managedvolume-helper.log"
LOG = logging.getLogger(__name__)
LOG_FILTER = log_util.setup_logging(DEBUG_LOGFILE)

ATTACH_TIMEOUT_SECONDS = 180


class UsageError(Exception):
    """Raised when usage is wrong"""


def write_json_output(data: Any) -> None:
    """Write output as JSON"""
    json_data = json.dumps(data)
    LOG.debug("OUTPUT: %s", json_data)
    sys.stdout.write(json_data)
    sys.stdout.write("\n")
    sys.stdout.flush()


def read_json_input() -> Any:
    """Parse JSON input"""
    data = sys.stdin.read()
    if not data:
        raise UsageError("Missing input")
    try:
        return json.loads(data)
    except (json.JSONDecodeError, UnicodeError):
        LOG.exception("Failed to parse input JSON")
        raise


def connector_info(_api: sp_api.StorPoolAPI, _args: argparse.Namespace) -> None:
    """Get connector info"""
    write_json_output(
        {
            "platform": platform.machine(),
            "os": platform.system().lower(),
            "host": platform.node(),
        }
    )


def attach(api: sp_api.StorPoolAPI, _args: argparse.Namespace) -> None:
    """Attach a volume."""
    data_in: Any = read_json_input()
    if "connection_info" in data_in:
        # oVirt 4.5.8+, unifying the input protocol
        data = data_in["connection_info"]
    else:
        # older versions that send connection_info directly
        data = data_in
    LOG.debug("Connection info: %s", data)
    global_id = data.get("data", {}).get("global_id")
    if not global_id:
        raise UsageError(f"Missing global_id in attach request input: {data}")
    client_id = sp_api.get_my_client_id()
    reassign = {
        "reassign": [{"rw": [str(client_id)], "volume": f"~{global_id}"}],
        "attachTimeout": ATTACH_TIMEOUT_SECONDS,
    }
    LOG.info("reassign data: %s", reassign)
    api.volumes_reassign_wait(reassign)
    write_json_output(
        {
            "type": "block",
            "path": f"/dev/storpool-byid/{global_id}",
        }
    )


def detach(api: sp_api.StorPoolAPI, _args: argparse.Namespace) -> None:
    """
    Detach a volume. Since not enough info is provided at the CinderLib
    adapter end, this is the point where the actual detachment is done.
    """
    data: Any = read_json_input()
    LOG.debug("Attachment info: %s", data)
    conn_data = data.get("connection_info", {}).get("data")
    if not data:
        raise UsageError(f"Missing connection_info.data in attachment info: {data}")
    global_id = conn_data.get("global_id")
    if not global_id:
        raise UsageError("Missing global_id in connection_info.data")
    client_id = sp_api.get_my_client_id()
    req = {"reassign": [{"detach": [str(client_id)], "volume": f"~{global_id}"}]}
    LOG.info("volumes_reassign_wait req=%s", req)
    api.volumes_reassign_wait(req)
    write_json_output({})


def main() -> None:
    """Main entry point"""

    LOG.addFilter(LOG_FILTER)

    parser = argparse.ArgumentParser(
        description="StorPool adapter for the VDSM managed volume helper",
    )
    parser.add_argument("--verbose", help="increase output verbosity", action="store_true")
    subparsers = parser.add_subparsers(title="commands")

    info = subparsers.add_parser(
        "connector_info", help="Get Connector info. Returns connector info"
    )
    info.set_defaults(command=connector_info)

    attach_parser = subparsers.add_parser(
        "attach", help="Attach volume. Returns attachment information"
    )
    attach_parser.set_defaults(command=attach)

    detach_parser = subparsers.add_parser("detach", help="Detach volume.")
    detach_parser.set_defaults(command=detach)

    api = sp_api.get_storpool_api()
    args = parser.parse_args()

    try:
        LOG.debug("Executing command %s", args.command.__name__)
        args.command(api, args)
    except BaseException:
        LOG.exception("Error while executing command")
        raise


if __name__ == "__main__":
    main()
