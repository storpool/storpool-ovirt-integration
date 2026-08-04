"""StorPool adapter for oVirt's Managed Storage dispatcher"""

# SPDX-FileCopyrightText: 2025 StorPool <support@storpool.com>
# SPDX-License-Identifier: Apache-2.0

import argparse
import json
import logging
import re
import sys
import traceback
import uuid
from typing import Any, Dict, List, Optional, Tuple

import psycopg2 as pg
from psycopg2 import sql

from sp_ovirt import log_util, sp_api

DEBUG_LOGFILE = "/var/log/ovirt-engine/managedblock/storpool.log"
LOG = logging.getLogger(__name__)
LOG_FILTER = log_util.setup_logging(DEBUG_LOGFILE)
GB_MULT = 1024 * 1024 * 1024
UUID_RE = re.compile("^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
DRIVER_VOLUME_TYPE = "storpool"
ADAPTER = "storpool"

# Python3.6 doesn't have __future__.annotations and can't deal with type stubs...
PGConnection = Any
PGCursor = Any
# Python3.6 doesn't have typing.Self...
TStorObj = Any


def migrate_schema(conn: PGConnection) -> None:
    """Create or migrate the DB schema"""

    versions: List[Tuple[int, List[sql.SQL]]] = [
        (
            1,
            [
                sql.SQL(
                    """
                CREATE TABLE sp_global_map (
                    sp_global_id VARCHAR(255) NOT NULL PRIMARY KEY,
                    ovirt_uuid VARCHAR(255) NOT NULL UNIQUE
                )
                """
                ),
            ],
        ),
        (
            2,
            [
                sql.SQL(
                    """
                ALTER TABLE sp_global_map
                    ADD COLUMN main_gid VARCHAR(255) DEFAULT NULL,
                    ADD COLUMN active_gid VARCHAR(255) DEFAULT NULL,
                    ADD COLUMN undo_gid VARCHAR(255) DEFAULT NULL
                """
                ),
                sql.SQL(
                    """
                CREATE INDEX sp_global_map_main_gid_idx
                ON sp_global_map (main_gid)
                """
                ),
            ],
        ),
    ]

    with conn.cursor() as cur:
        cur.execute(
            sql.SQL(
                """
            CREATE TABLE IF NOT EXISTS sp_schema_version (
                version INTEGER NOT NULL PRIMARY KEY
            )
            """
            )
        )
        cur.execute(sql.SQL("SELECT version FROM sp_schema_version ORDER BY version DESC LIMIT 1"))
        row = cur.fetchone()
        version = int(row[0]) if row else 0

    conn.commit()

    for v, commands in versions:
        if v > version:
            with conn.cursor() as cur:
                for c in commands:
                    cur.execute(c)
                cur.execute(sql.SQL("INSERT INTO sp_schema_version (version) VALUES (%s)"), (v,))
            conn.commit()


def get_db_conn(db_url: str) -> PGConnection:
    """Establish DB connection and migrate schema as needed"""
    conn = pg.connect(db_url.replace("postgresql+psycopg2://", "postgresql://"))
    migrate_schema(conn)
    return conn


class StorObj:
    """
    StorPool Storage Object

    Represents a StorPool volume or snapshot, its StorPool global ID, oVirt
    UUID, as well as related "main" oVirt disk (by its initial StorPool global
    ID) and optionally its "active image" and "undo image" (also by their
    StorPool global IDs).
    """

    def __init__(  # pylint: disable=too-many-arguments, too-many-positional-arguments
        self,
        global_id: str,
        ovirt_uuid: str,
        main_gid: Optional[str] = None,
        active_gid: Optional[str] = None,
        undo_gid: Optional[str] = None,
    ):
        self.global_id: str = global_id
        self.ovirt_uuid: str = ovirt_uuid
        self.main_gid: Optional[str] = main_gid
        self.active_gid: Optional[str] = active_gid
        self.undo_gid: Optional[str] = undo_gid

    def _update_active(self, cur: PGCursor) -> None:
        """Update the active_gid and undo_gid for a global_id"""
        cur.execute(
            sql.SQL(
                """
                UPDATE sp_global_map
                SET active_gid = %s, undo_gid = %s
                WHERE sp_global_id = %s
                """
            ),
            (self.active_gid, self.undo_gid, self.global_id),
        )

    def register(self, conn: PGConnection, activate_for: Optional[TStorObj] = None) -> None:
        """Register a new object, optionally activates it in the given main volume."""
        LOG.info(
            "Registering globalId %s -> oVirt UUID %s main_gid=%s active_gid=%s undo_gid=%s",
            self.global_id,
            self.ovirt_uuid,
            self.main_gid,
            self.active_gid,
            self.undo_gid,
        )
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL(
                    """
                    INSERT INTO sp_global_map
                    (sp_global_id, ovirt_uuid, main_gid, active_gid, undo_gid)
                    VALUES (%s, %s, %s, %s, %s)
                    """
                ),
                (
                    self.global_id,
                    self.ovirt_uuid,
                    self.main_gid,
                    self.active_gid,
                    self.undo_gid,
                ),
            )
            if activate_for is not None:
                assert self.main_gid is not None
                assert activate_for.global_id == self.main_gid
                assert activate_for.active_gid != self.global_id
                assert activate_for.undo_gid != self.global_id
                activate_for.activate(cur, self.global_id)
        conn.commit()

    def activate(self, cur: PGCursor, to_activate_gid: str) -> None:
        """Activate given volume, keeping the currently active one for undo."""
        self.undo_gid = self.active_gid
        self.active_gid = to_activate_gid
        LOG.info(
            "Activating volume %s for main volume %s (undo=%s)",
            to_activate_gid,
            self.global_id,
            self.undo_gid,
        )
        self._update_active(cur)

    def deactivate(self, conn: PGConnection) -> None:
        """Deactivate currently active volume, restoring the one saved as undo."""
        LOG.info(
            "Deactivating active_gid for %s to %s (was %s)",
            self.global_id,
            self.undo_gid,
            self.active_gid,
        )
        self.active_gid = self.undo_gid
        self.undo_gid = None
        with conn.cursor() as cur:
            self._update_active(cur)
        conn.commit()

    def is_main(self) -> bool:
        """Check if object is the main volume"""
        return self.main_gid is None or self.main_gid == self.global_id

    def is_active(self) -> bool:
        """Check if object is the active volume"""
        return self.active_gid is None or self.active_gid == self.global_id

    @staticmethod
    def load_by_uuid(conn: PGConnection, ovirt_uuid: str) -> TStorObj:
        """Load StorObj by oVirt UUID"""
        LOG.info("Lookup oVirt UUID %s", ovirt_uuid)
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL(
                    """
                    SELECT sp_global_id, main_gid, active_gid, undo_gid
                    FROM sp_global_map
                    WHERE ovirt_uuid = %s
                    """
                ),
                (ovirt_uuid,),
            )
            result = cur.fetchone()
            if not result:
                LOG.error("No globalId found for oVirt UUID %s", ovirt_uuid)
                raise RuntimeError(f"No globalId found for oVirt UUID {ovirt_uuid}")
            global_id = result[0]
            main_gid = result[1]
            active_gid = result[2]
            undo_gid = result[3]
            LOG.info(
                "oVirt UUID %s -> globalId %s, main_gid %s, active_gid %s, undo_gid %s",
                ovirt_uuid,
                global_id,
                main_gid,
                active_gid,
                undo_gid,
            )
            return StorObj(global_id, ovirt_uuid, main_gid, active_gid, undo_gid)

    @staticmethod
    def load_by_gid(conn: PGConnection, global_id: str) -> TStorObj:
        """Load StorObj by global ID"""
        LOG.info("Lookup global ID %s", global_id)
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL(
                    """
                    SELECT ovirt_uuid, main_gid, active_gid, undo_gid
                    FROM sp_global_map
                    WHERE sp_global_id = %s
                    """
                ),
                (global_id,),
            )
            result = cur.fetchone()
            if not result:
                LOG.error("No globalId %s found", global_id)
                raise RuntimeError(f"No globalId {global_id} found")
            ovirt_uuid = result[0]
            main_gid = result[1]
            active_gid = result[2]
            undo_gid = result[3]
            LOG.info(
                "global_id %s -> oVirt UUID %s, main_gid %s, active_gid %s, undo_gid %s",
                global_id,
                ovirt_uuid,
                main_gid,
                active_gid,
                undo_gid,
            )
            return StorObj(global_id, ovirt_uuid, main_gid, active_gid, undo_gid)

    def get_disk_objects(self, conn: PGConnection) -> List[TStorObj]:
        """Get all objects for the given disk"""
        LOG.info("Find disk objects for %s", self.global_id)
        with conn.cursor() as cur:
            cur.execute(
                sql.SQL(
                    """
                    SELECT sp_global_id, ovirt_uuid, main_gid, active_gid
                    FROM sp_global_map
                    WHERE main_gid = %s AND sp_global_id <> %s
                    """
                ),
                (self.global_id, self.global_id),
            )
            result: List[StorObj] = [StorObj(i[0], i[1], i[2], i[3]) for i in cur.fetchall()]
            LOG.info(
                "Disk objects for %s: %s",
                self.global_id,
                ", ".join([i.global_id for i in result]),
            )
            return result


def _add_common_arguments(parser: argparse.ArgumentParser) -> None:
    """Add common args"""
    parser.add_argument("driver", help="The driver parameters")
    parser.add_argument("db_url", help="The database url")
    parser.add_argument("correlation_id", help="ovirt-engine correlation_id for the action")


def respond(s: str, correlation_id: Optional[str] = None) -> None:
    """Respond to oVirt engine"""
    if correlation_id:
        LOG.debug("OUTPUT: %s:%s", correlation_id, s)
        prefix = correlation_id
    else:
        LOG.error("OUTPUT: error:%s", s)
        prefix = "error"
    sys.stdout.write(f"{prefix}:{s}")
    sys.stdout.flush()


def create_volume(api: sp_api.StorPoolAPI, conn: PGConnection, args: argparse.Namespace) -> None:
    """Create a volume"""
    data: Dict[str, Any] = {
        "size": int(args.size) * GB_MULT,
        "tags": {
            "ovirt_uuid": args.volume_id,
        },
    }
    LOG.info("volume_create data=%s", data)
    resp = api.volume_create(data=data)
    LOG.info("volume_create response=%s", resp)
    StorObj(resp["globalId"], args.volume_id).register(conn)


def _do_volume_delete(
    api: sp_api.StorPoolAPI, global_id: str, ignore_not_exist: bool = False
) -> None:
    """Delete StorPool volume"""
    LOG.info("volume_delete volume=%s", global_id)
    try:
        api.volume_delete(f"~{global_id}")
    except sp_api.StorPoolAPIError as e:
        if ignore_not_exist and e.name in {"objectDoesNotExist", "invalidParam"}:
            LOG.info("ignoring StorPool API error %s", e)
            return
        raise


def _do_snapshot_delete(
    api: sp_api.StorPoolAPI, global_id: str, ignore_not_exist: bool = False
) -> None:
    """Delete StorPool snapshot"""
    LOG.info("snapshot_delete snapshot=%s", global_id)
    try:
        api.snapshot_delete(f"~{global_id}")
    except sp_api.StorPoolAPIError as e:
        if ignore_not_exist and e.name in {"objectDoesNotExist", "invalidParam"}:
            LOG.info("ignoring StorPool API error %s", e)
            return
        raise


def delete_volume(api: sp_api.StorPoolAPI, conn: PGConnection, args: argparse.Namespace) -> None:
    """Delete a volume"""
    vol: StorObj = StorObj.load_by_uuid(conn, args.volume_id)
    if vol.is_main():
        LOG.info("delete_volume request for main volume %s", vol.global_id)
        objs = vol.get_disk_objects(conn)
        # clean up any child objects that oVirt assumes would be gone with this operation
        for obj in objs:
            _do_volume_delete(api, obj.global_id, ignore_not_exist=True)
            _do_snapshot_delete(api, obj.global_id, ignore_not_exist=True)
        # delete the main volume
        _do_volume_delete(api, vol.global_id, ignore_not_exist=True)
    else:
        assert vol.main_gid
        LOG.info(
            "delete_volume request for preview volume %s, main %s",
            vol.global_id,
            vol.main_gid,
        )
        main_vol: StorObj = StorObj.load_by_gid(conn, vol.main_gid)
        if main_vol.active_gid == vol.global_id:
            main_vol.deactivate(conn)
        _do_volume_delete(api, vol.global_id)


def _construct_connector_info(global_id: str, args: argparse.Namespace) -> str:
    """Construct connector info from args"""
    resp = json.dumps(
        {
            "adapter": ADAPTER,
            "driver_volume_type": DRIVER_VOLUME_TYPE,
            "data": {
                "volume": str(args.volume_id),
                "global_id": str(global_id),
                "access_mode": "rw",
            },
        }
    )
    return resp


def connect_volume(_api: sp_api.StorPoolAPI, conn: PGConnection, args: argparse.Namespace) -> None:
    """Connect a volume to a VDSM host"""
    global_id = StorObj.load_by_uuid(conn, args.volume_id).global_id
    LOG.info(
        "connect_volume volume_id=%s global_id=%s connector_info=%s",
        args.volume_id,
        global_id,
        args.connector_info,
    )
    resp = _construct_connector_info(global_id, args)
    return respond(resp, args.correlation_id)


def disconnect_volume(
    _api: sp_api.StorPoolAPI, conn: PGConnection, args: argparse.Namespace
) -> None:
    """
    Disconnect a volume. This call is not provided the specific connection info (i.e.
    the KVM host to disconnect), so it is basically a no-op.
    The VDSM handles the actual disconnection at the VDSM managed volume helper/adapter.
    """
    global_id = StorObj.load_by_uuid(conn, args.volume_id).global_id
    LOG.info("disconnect_volume volume_id=%s global_id=%s", args.volume_id, global_id)


def extend_volume(api: sp_api.StorPoolAPI, conn: PGConnection, args: argparse.Namespace) -> None:
    """Extend a volume"""
    vol: StorObj = StorObj.load_by_uuid(conn, args.volume_id)
    if not vol.is_active():
        assert vol.active_gid
        LOG.info("switching to active volume %s", vol.active_gid)
        vol = StorObj.load_by_gid(conn, vol.active_gid)
    data: Dict[str, Any] = {
        "size": int(args.size) * GB_MULT,
    }
    LOG.info("volume_update volume_id=%s data=%s", vol.global_id, data)
    api.volume_update(f"~{vol.global_id}", data=data)


def _all_clusters(resp: Any, call: str) -> Optional[Dict[str, Any]]:
    """
    Unpack a MultiCluster/AllClusters reply into {cluster name: inner data}.

    Every entry carries either the full wrapped reply of the per-cluster call or
    an error (no bridge to that subcluster, for instance). The local cluster is
    reported as '#local'. Returns None if any subcluster could not be read, since
    a partial view is not usable for a total.
    """
    clusters: Dict[str, Any] = {}
    for entry in resp.get("clusters", []):
        name = entry.get("cluster") or entry.get("clusterId") or "<unnamed>"
        if "response" not in entry:
            LOG.warning("%s failed on cluster %s: %s", call, name, entry.get("error"))
            return None
        clusters[name] = entry["response"]["data"]
    if not clusters:
        LOG.warning("%s reported no clusters", call)
        return None
    return clusters


def _multicluster_capacity(api: sp_api.StorPoolAPI) -> Optional[Tuple[int, int]]:
    """
    Sum the default volume template's capacity and free space over the subclusters.

    Each subcluster has its own default template (the names need not match) and
    its own disks, and VolumeTemplatesStatus derives capacity/free from just that
    subcluster's disks, so the figures add up across the multicluster.
    AllClusters covers the subclusters in our location, which is the set we can
    provision into; clusters in other locations are excluded by the API.

    Note the sum bounds the total space, not the largest single volume: a volume
    lives in one subcluster, so the biggest one that fits is limited by the
    largest subcluster's free space.

    Returns None when any subcluster's figures are unusable, so the caller can
    report 'unknown' rather than a total that is quietly missing a subcluster.
    """
    configs = _all_clusters(api.mgmt_config_all_clusters(), "MgmtConfig")
    statuses = _all_clusters(api.volume_templates_status_all_clusters(), "VolumeTemplatesStatus")
    if configs is None or statuses is None:
        return None

    total = 0
    free = 0
    for cluster, config in configs.items():
        name = config.get("defaultTemplate", {}).get("name")
        if not name:
            LOG.warning("cluster %s has no defaultTemplate configured", cluster)
            return None
        templates = statuses.get(cluster)
        if templates is None:
            LOG.warning("cluster %s missing from VolumeTemplatesStatus", cluster)
            return None
        stored = next(
            (t.get("stored") or {} for t in templates if t.get("name") == name),
            None,
        )
        if stored is None:
            LOG.warning("default template %s not found on cluster %s", name, cluster)
            return None
        # Both are null for a template with neither replication nor erasure
        # coding configured -- there is no capacity to add up in that case.
        if stored.get("capacity") is None or stored.get("free") is None:
            LOG.warning("cluster %s template %s reports no capacity", cluster, name)
            return None
        LOG.info(
            "cluster %s default template %s capacity=%s free=%s",
            cluster,
            name,
            stored["capacity"],
            stored["free"],
        )
        total += stored["capacity"]
        free += stored["free"]
    return total, free


def storage_stats(api: sp_api.StorPoolAPI, _conn: PGConnection, args: argparse.Namespace) -> None:
    """
    Get storage stats.

    oVirt reads total_capacity_gb/free_capacity_gb out of the response and
    persists them as the managed block storage domain's capacity. The figures are
    summed over the subclusters' default volume templates, since volumes are
    created without an explicit template.

    A subcluster we cannot read would silently shrink the totals, so those cases
    answer with the Cinder 'unknown' sentinel instead: oVirt then keeps its last
    known values rather than persisting a wrong, smaller number. An unreachable
    API is a different matter and is left to fail the command, as it does for
    every other adapter operation.
    """
    capacity = _multicluster_capacity(api)
    if capacity is None:
        stats: Dict[str, Any] = {
            "total_capacity_gb": "unknown",
            "free_capacity_gb": "unknown",
        }
    else:
        total, free = capacity
        stats = {
            "total_capacity_gb": total / GB_MULT,
            "free_capacity_gb": free / GB_MULT,
        }
    LOG.info("storage_stats refresh=%s stats=%s", args.refresh, stats)
    respond(json.dumps(stats), args.correlation_id)


def save_device(_api: sp_api.StorPoolAPI, _conn: PGConnection, _args: argparse.Namespace) -> None:
    """Save device"""


def get_connection_info(
    api: sp_api.StorPoolAPI, conn: PGConnection, args: argparse.Namespace
) -> None:
    """Get connection (attachment) info"""
    global_id = StorObj.load_by_uuid(conn, args.volume_id).global_id
    LOG.info("get_connection_info volume_id=%s global_id=%s", args.volume_id, global_id)
    all_attachments = api.attachments_list()
    LOG.info("%s attachments found", len(all_attachments))
    attachments = [a for a in all_attachments if a.get("globalId") == global_id]
    if len(attachments) == 0:
        LOG.info("no attachments for global_id %s", global_id)
        return respond("{}", args.correlation_id)
    LOG.debug("%s attachments found: %s", len(attachments), attachments)
    resp = _construct_connector_info(global_id, args)
    return respond(resp, args.correlation_id)


def clone_volume(api: sp_api.StorPoolAPI, conn: PGConnection, args: argparse.Namespace) -> None:
    """Clone a volume"""
    source_global_id = StorObj.load_by_uuid(conn, args.volume_id).global_id
    data: Dict[str, Any] = {
        "baseOn": f"~{source_global_id}",
        "tags": {
            "ovirt_uuid": args.cloned_vol_id,
        },
    }
    LOG.info("volume_create(clone) data=%s", data)
    resp = api.volume_create(data=data)
    LOG.info("volume_create(clone) response=%s", resp)
    StorObj(resp["globalId"], args.cloned_vol_id).register(conn)


def create_snapshot(api: sp_api.StorPoolAPI, conn: PGConnection, args: argparse.Namespace) -> None:
    """Create a snapshot"""
    vol: StorObj = StorObj.load_by_uuid(conn, args.volume_id)
    snapshot_id = str(uuid.uuid1())
    data: Dict[str, Any] = {
        "name": "",
        "tags": {
            "ovirt_uuid": snapshot_id,
        },
    }
    LOG.info("snapshot_create volume_id=%s data=%s", vol.global_id, data)
    resp = api.snapshot_create(f"~{vol.global_id}", data=data)
    LOG.info("snapshot_create response=%s", resp)
    if vol.main_gid:
        LOG.info(
            "Volume is part of a VM chain, will set snapshot main_gid to %s",
            vol.main_gid,
        )
    StorObj(resp["snapshotGlobalId"], snapshot_id, vol.main_gid or vol.global_id).register(conn)
    respond(snapshot_id, args.correlation_id)


def remove_snapshot(api: sp_api.StorPoolAPI, conn: PGConnection, args: argparse.Namespace) -> None:
    """Remove a snapshot"""
    snap_global_id = StorObj.load_by_uuid(conn, args.snapshot_id).global_id
    _do_snapshot_delete(api, snap_global_id)


def create_volume_from_snapshot(
    api: sp_api.StorPoolAPI, conn: PGConnection, args: argparse.Namespace
) -> None:
    """Create volume from a snapshot

    args.volume_id is deliberately ignored. oVirt is not consistent about which
    id it puts there -- for the cold OVA export it passes the image group (disk)
    id, which is never a key in sp_global_map. The snapshot is authoritative:
    main_gid is by construction the volume the snapshot was taken from. This is
    the same reason remove_snapshot() resolves everything from snapshot_id.
    """
    snap: StorObj = StorObj.load_by_uuid(conn, args.snapshot_id)
    if not snap.main_gid:
        raise RuntimeError(f"Snapshot {args.snapshot_id} ({snap.global_id}) has no main volume")
    main_vol: StorObj = StorObj.load_by_gid(conn, snap.main_gid)
    new_vol_id = str(uuid.uuid1())
    data: Dict[str, Any] = {
        "parent": f"~{snap.global_id}",
        "tags": {
            "ovirt_uuid": new_vol_id,
        },
    }
    LOG.info("volume_create(snapshot) data=%s", data)
    resp = api.volume_create(data=data)
    LOG.info("volume_create(snapshot) response=%s", resp)
    vol = StorObj(resp["globalId"], new_vol_id, main_vol.global_id)
    vol.register(conn, activate_for=main_vol)
    respond(new_vol_id, args.correlation_id)


def main() -> None:  # pylint: disable=too-many-locals, too-many-statements
    """Main entry point"""

    LOG.addFilter(LOG_FILTER)

    parser = argparse.ArgumentParser(
        description="StorPool adapter for the oVirt Cinder Library client",
    )
    subparsers = parser.add_subparsers(title="commands")

    create_parser = subparsers.add_parser(
        "create_volume", help="Create a volume. return CinderLib metadata"
    )
    create_parser.set_defaults(command=create_volume)
    _add_common_arguments(create_parser)
    create_parser.add_argument("volume_id", help="The volume id")
    create_parser.add_argument("size", help="The size needed for the volume")

    delete_parser = subparsers.add_parser(
        "delete_volume", help="Delete a volume. return CinderLib metadata"
    )
    delete_parser.set_defaults(command=delete_volume)
    _add_common_arguments(delete_parser)
    delete_parser.add_argument("volume_id", help="The volume id")

    connect_parser = subparsers.add_parser("connect_volume", help="Get volume connection info")
    connect_parser.set_defaults(command=connect_volume)
    _add_common_arguments(connect_parser)
    connect_parser.add_argument("volume_id", help="The volume id")
    connect_parser.add_argument("connector_info", help="The connector information")

    disconnect_parser = subparsers.add_parser("disconnect_volume", help="disconnect a volume")
    disconnect_parser.set_defaults(command=disconnect_volume)
    _add_common_arguments(disconnect_parser)
    disconnect_parser.add_argument("volume_id", help="The volume id")

    extend_parser = subparsers.add_parser("extend_volume", help="Extend a volume")
    extend_parser.set_defaults(command=extend_volume)
    _add_common_arguments(extend_parser)
    extend_parser.add_argument("volume_id", help="The volume id")
    extend_parser.add_argument("size", help="The size needed for the volume")

    storage_stats_parser = subparsers.add_parser("storage_stats", help="Get the storage status")
    storage_stats_parser.set_defaults(command=storage_stats)
    _add_common_arguments(storage_stats_parser)
    storage_stats_parser.add_argument("refresh", help="True if latest data is required")

    save_device_parser = subparsers.add_parser("save_device", help="save a device")
    save_device_parser.set_defaults(command=save_device)
    _add_common_arguments(save_device_parser)
    save_device_parser.add_argument("volume_id", help="The volume id")
    save_device_parser.add_argument("device", help="The device")

    connection_info_parser = subparsers.add_parser(
        "get_connection_info", help="retrieve volume attachment connection info"
    )
    connection_info_parser.set_defaults(command=get_connection_info)
    _add_common_arguments(connection_info_parser)
    connection_info_parser.add_argument("volume_id", help="The volume id")

    clone_parser = subparsers.add_parser("clone_volume", help="Clone a volume")
    clone_parser.set_defaults(command=clone_volume)
    _add_common_arguments(clone_parser)
    clone_parser.add_argument("volume_id", help="The source volume id")
    clone_parser.add_argument("cloned_vol_id", help="The cloned volume id")

    create_snapshot_parser = subparsers.add_parser("create_snapshot", help="create snapshot ")
    create_snapshot_parser.set_defaults(command=create_snapshot)
    _add_common_arguments(create_snapshot_parser)
    create_snapshot_parser.add_argument("volume_id", help="The volume id")

    remove_snapshot_parser = subparsers.add_parser("remove_snapshot", help="remove a snapshot ")
    remove_snapshot_parser.set_defaults(command=remove_snapshot)
    _add_common_arguments(remove_snapshot_parser)
    remove_snapshot_parser.add_argument("snapshot_id", help="The snapshot id")
    remove_snapshot_parser.add_argument("volume_id", help="Snapshots's volume id")

    create_volume_from_snapshot_parser = subparsers.add_parser(
        "create_volume_from_snapshot", help="create a volume from a snapshot"
    )
    create_volume_from_snapshot_parser.set_defaults(command=create_volume_from_snapshot)
    _add_common_arguments(create_volume_from_snapshot_parser)
    create_volume_from_snapshot_parser.add_argument("volume_id", help="Snapshots's volume id")
    create_volume_from_snapshot_parser.add_argument("snapshot_id", help="The snapshot id")

    args = parser.parse_args()

    if not getattr(args, "command", None):
        parser.print_help()
        sys.exit()

    try:
        api = sp_api.get_storpool_api(args.driver)
        conn = get_db_conn(args.db_url)
        LOG_FILTER.add_sensitive(args.db_url)
        LOG_FILTER.add_sensitive_driver_fields(args.driver)
        LOG.info("Executing command %s args=%s", args.command.__name__, args)
        args.command(api, conn, args)
    except BaseException as e:  # pylint: disable=broad-exception-caught
        LOG.exception("Failure executing command %s", sys.argv[1])
        sys.stderr.write(traceback.format_exc())
        sys.stderr.flush()
        sys.stdout.write(f"error:{e}")
        sys.stdout.flush()
        sys.exit(1)


if __name__ == "__main__":
    main()
