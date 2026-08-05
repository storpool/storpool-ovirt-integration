"""StorPool Vdsm hook handler"""

# SPDX-FileCopyrightText: 2025 StorPool <support@storpool.com>
# SPDX-License-Identifier: Apache-2.0

import json
import logging
import os
import pathlib
import sys
from enum import Enum
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple, Union
from xml.dom import minidom

from sp_ovirt import log_util, sp_api

ME = pathlib.Path(sys.argv[0]).absolute()
HOOK = ME.parent.name
DEBUG_LOG = "/var/log/vdsm/vdsm-hook.log"
LOG = logging.getLogger(HOOK)
LOG_FILTER = log_util.setup_logging(DEBUG_LOG)
ENV_HOOK_DOMXML = "_hook_domxml"
ENV_HOOK_JSON = "_hook_json"
ATTACH_TIMEOUT_SECONDS = 180
DISCARD_BUSES = ("virtio", "scsi", "sata", "ide")
DISCARD_MODE = "unmap"


TJson = Any
TXmlHook = Callable[[minidom.Document], Optional[bool]]
TJsonHook = Callable[[TJson], Optional[bool]]


class HookType(Enum):
    """Hook Type"""

    XML = 1
    JSON = 2


HOOKS: Dict[Tuple[HookType, str], List[Union[TXmlHook, TJsonHook]]] = {}


def _register_hook(t: HookType, n: str, f: Union[TXmlHook, TJsonHook]) -> None:
    """Registers a hook. Don't call directly, use @xml_hook or @json_hook instead."""
    key = (t, n)
    if key not in HOOKS:
        HOOKS[key] = [f]
    else:
        HOOKS[key].append(f)


def xml_hook(name: str) -> Callable[[TXmlHook], TXmlHook]:
    """
    Registers an XML hook.

    Usage:

    @xml_hook("before_vm_start")
    def adjust_partition(xml_data: minidom.Document) -> Optional[bool]:
        changed = False
        for p in xml_data.getElementsByTagName("partition"):
            if ...
                changed = True
        return changed
    """

    def _register(f: TXmlHook) -> TXmlHook:
        _register_hook(HookType.XML, name, f)
        return f

    return _register


def json_hook(name: str) -> Callable[[TJsonHook], TJsonHook]:
    """
    Registers a JSON hook.

    Example:

    @json_hook("after_get_all_vm_stats")
    def filter_external(json_data: TJson) -> Optional[bool]:
        json_data[:] = [i for i in json_data if not i.get("vmName", "").startswith("external")]
        return True
    """

    def _register(f: TJsonHook) -> TJsonHook:
        _register_hook(HookType.JSON, name, f)
        return f

    return _register


def read_domxml() -> Optional[minidom.Document]:
    """Load the hook file"""
    if ENV_HOOK_DOMXML not in os.environ:
        LOG.info("Not an XML hook, no %s in env", ENV_HOOK_DOMXML)
        return None
    hook_file = pathlib.Path(os.environ[ENV_HOOK_DOMXML])
    if not hook_file.is_file():
        LOG.info("Not an XML hook, not a file: %s", hook_file)
        return None
    if hook_file.stat().st_size == 0:
        LOG.info("Empty XML document")
        return minidom.Document()
    LOG.info("Reading XML hook data from %s", hook_file)
    with open(hook_file, encoding="UTF-8") as f:
        data = minidom.parse(f)
        if LOG.level <= logging.DEBUG:
            LOG.debug("\n%s\n", data.toxml())
        return data


def write_domxml(data: Optional[minidom.Document]) -> None:
    """Write the hook file"""
    if data is None:
        return
    hook_file = pathlib.Path(os.environ[ENV_HOOK_DOMXML])
    LOG.info("Writing XML hook data to %s", hook_file)
    with open(hook_file, "wb") as f:
        xml_bytes = data.toxml(encoding="UTF-8")
        if LOG.level <= logging.DEBUG:
            LOG.debug("\n%s\n", xml_bytes.decode("UTF-8"))
        f.write(xml_bytes)


def read_json() -> Optional[TJson]:
    """Load the hook file"""
    if ENV_HOOK_JSON not in os.environ:
        LOG.info("Not a JSON hook, no %s in env", ENV_HOOK_JSON)
        return None
    hook_file = pathlib.Path(os.environ[ENV_HOOK_JSON])
    if not hook_file.is_file():
        LOG.info("Not a JSON hook, file does not exist: %s", hook_file)
        return None
    LOG.info("Reading JSON hook data from %s", hook_file)
    with open(hook_file, encoding="UTF-8") as f:
        data = json.load(f)
        if LOG.level <= logging.DEBUG:
            LOG.debug("\n%s\n", json.dumps(data, indent=2))
        return data


def write_json(data: Optional[TJson]) -> None:
    """Write the hook file"""
    if data is None:
        return
    hook_file = pathlib.Path(os.environ[ENV_HOOK_JSON])
    LOG.info("Writing JSON hook data to %s", hook_file)
    with open(hook_file, "w", encoding="UTF-8") as f:
        text = json.dumps(data, indent=2)
        if LOG.level <= logging.DEBUG:
            LOG.debug("\n%s\n", text)
        f.write(text)


def _get_global_id(dev: str) -> Optional[str]:
    """
    Get StorPool global id in case this is a managed volume pointing to a StorPool block device.
    """
    if not dev.startswith("/run/vdsm/managedvolumes/"):
        LOG.info("Not a managed volume, dev=%s", dev)
        return None
    dev_path = pathlib.Path(dev)
    if not dev_path.exists() or not dev_path.is_symlink():
        LOG.info("Source dev does not exist or not a symlink: %s", dev)
        return None
    # Can't use dev_path.resolve() since it will go all the way to the actual block device,
    # instead of showing us the /dev/storpool-byid symlink that has the global ID.
    # (Also can't use Path.readlink() since it is not available in Python 3.6.)
    link_dev = os.readlink(dev)
    if not link_dev.startswith(str(sp_api.DEV_STORPOOL_BYID)):
        LOG.info("Not a link to %s: %s", sp_api.DEV_STORPOOL_BYID, dev)
        return None
    volume_id = pathlib.Path(link_dev).name
    LOG.info("Managed volume: %s", dev)
    LOG.info("StorPool global ID: %s", volume_id)
    return volume_id


def _direct_child(parent: minidom.Element, tag: str) -> Optional[minidom.Element]:
    """
    Find a direct child element by tag name.

    Unlike getElementsByTagName() this ignores deeper descendants, e.g. the driver
    and source tags nested in a backingStore or mirror tag.
    """
    for node in parent.childNodes:
        if isinstance(node, minidom.Element) and node.tagName == tag:
            return node
    return None


def _iter_storpool_disks(dom: minidom.Document) -> Iterator[Tuple[minidom.Element, str]]:
    """
    Parse the VM DOM, yielding each disk element backed by a StorPool volume along with
    the global ID of that volume.
    """
    for disk in dom.getElementsByTagName("disk"):
        disk_type = disk.getAttribute("type")
        disk_device = disk.getAttribute("device")
        if disk_type != "block" or disk_device != "disk":
            LOG.info("Ignoring disk type=%s device=%s", disk_type, disk_device)
            continue
        source = _direct_child(disk, "source")
        if source is None:
            LOG.info("No source tag")
            continue
        source_dev = source.getAttribute("dev")
        if not source_dev:
            LOG.info("Source tag has no dev attribute")
            continue
        volume_id = _get_global_id(source_dev)
        if not volume_id:
            continue
        yield disk, volume_id


def _get_storpool_volumes(dom: minidom.Document) -> List[str]:
    """
    Parse the VM DOM, extracting StorPool volume global IDs by verifying them in the VM state.
    """
    return [volume_id for _, volume_id in _iter_storpool_disks(dom)]


@xml_hook("before_vm_start")
def fence_attachments(dom: minidom.Document) -> None:
    """
    Make sure StorPool attachments are exclusive to this client to prevent
    data corruption in case stale attachment are active somewhere else.

    Does not modify the DOM.
    """
    api = sp_api.get_storpool_api()
    my_client_id = sp_api.get_my_client_id()
    LOG.debug("Local client_id: %s", my_client_id)
    global_ids = _get_storpool_volumes(dom)
    if len(global_ids) > 0:
        LOG.info("Fencing volumes for safe VM start: %s", ", ".join(global_ids))
        req = {
            "reassign": [
                {
                    "detach": "all",
                    "force": True,
                    "rw": [str(my_client_id)],
                    "volume": f"~{global_id}",
                }
                for global_id in global_ids
            ],
            "attachTimeout": ATTACH_TIMEOUT_SECONDS,
        }
        LOG.debug("volumes_reassign_wait %s", req)
        api.volumes_reassign_wait(req)


@xml_hook("before_vm_start")
@xml_hook("before_disk_hotplug")
def enable_discard(dom: minidom.Document) -> bool:
    """
    Force discard pass-through on StorPool-backed disks so that trim/unmap in the guest
    frees up the space in the StorPool volume.

    ovirt-engine only offers its own "Enable Discard" for LUN and image disks, never for
    managed block ones, so it never emits discard for our volumes. Drop this once the
    engine learns to do it by itself.

    DISCARD_BUSES is the same set of buses the engine considers discard capable in
    DiskVmElementValidator.isPassDiscardSupported(), so that dropping this hook later
    does not change the behaviour of any disk.

    Modifies the DOM.
    """
    is_altered = False
    for disk, volume_id in _iter_storpool_disks(dom):
        target = _direct_child(disk, "target")
        bus = target.getAttribute("bus") if target is not None else ""
        if bus not in DISCARD_BUSES:
            LOG.info("Not enabling discard on bus=%s for %s", bus or "(none)", volume_id)
            continue
        driver = _direct_child(disk, "driver")
        if driver is None:
            # Both ovirt-engine and Vdsm always emit a driver tag for a disk device,
            # so this should not happen. Managed volumes are always raw.
            LOG.warning("No driver tag for %s, adding one", volume_id)
            driver = dom.createElement("driver")
            driver.setAttribute("name", "qemu")
            driver.setAttribute("type", "raw")
            disk.appendChild(driver)
        if driver.getAttribute("discard") == DISCARD_MODE:
            LOG.info("Discard is already %s for %s", DISCARD_MODE, volume_id)
            continue
        LOG.info("Setting discard=%s on bus=%s for %s", DISCARD_MODE, bus, volume_id)
        driver.setAttribute("discard", DISCARD_MODE)
        is_altered = True
    return is_altered


def _run_hooks(
    hooks: List[Union[TXmlHook, TJsonHook]],
    hook_type: HookType,
    data: Union[minidom.Document, TJson],
) -> None:
    """Run hooks, passing along the data, then save it if it was altered."""
    is_altered = False
    for f in hooks:
        LOG.debug("Calling %s", f.__name__)
        if f(data):
            is_altered = True
    if is_altered:
        if hook_type == HookType.XML:
            write_domxml(data)
        else:
            write_json(data)


def main() -> None:
    """Main entry point"""
    LOG.addFilter(LOG_FILTER)
    LOG.info("Running for hook %s as %s", HOOK, ME)
    try:
        data: Union[minidom.Document, TJson] = read_domxml()
        hook_type = HookType.XML
        if data is None:
            data = read_json()
            if data is None:
                LOG.warning("Neither XML nor JSON document could be loaded, using empty dictionary")
                data = {}
            hook_type = HookType.JSON
        hooks: List[Union[TXmlHook, TJsonHook]] = HOOKS.get((hook_type, HOOK), [])
        _run_hooks(hooks, hook_type, data)
    except BaseException as e:  # pylint: disable=broad-exception-caught
        LOG.exception("Failed handling hook %s", HOOK)
        sys.stderr.write(f"Failed handling hook {HOOK}: {e}")
        sys.exit(2)


if __name__ == "__main__":
    main()
