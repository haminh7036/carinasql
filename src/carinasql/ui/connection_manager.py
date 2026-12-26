# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Connection, multi-DB driver, SSH tunnel ownership, and catalog state manager."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable

from carinasql.config import ConnectionProfile
from carinasql.db import DatabaseDriver, DatabaseError, SchemaObject, TableObject
from carinasql.sql_complete import ForeignKeyRef, SchemaCatalog

DbKey = tuple[str, str]


def close_unique_drivers(drivers: Iterable[DatabaseDriver]) -> None:
    """Close each unique driver instance once, ignoring close errors."""
    seen: set[int] = set()
    for driver in drivers:
        if id(driver) in seen:
            continue
        seen.add(id(driver))
        try:
            driver.close()
        except Exception:
            pass


class ConnectionManager:
    """Own active drivers, multi-DB handles, introspection snapshots, and tunnel handoff."""

    def __init__(self) -> None:
        self.drivers: dict[str, DatabaseDriver] = {}
        self.db_drivers: dict[DbKey, DatabaseDriver] = {}
        self.server_databases: dict[str, list[str]] = {}
        self.profiles: dict[str, ConnectionProfile] = {}
        self.catalogs: dict[DbKey, SchemaCatalog] = {}
        self.schema_objects: dict[DbKey, dict[str, list[TableObject]]] = {}
        self.extended_objects: dict[DbKey, dict[str, list[SchemaObject]]] = {}
        self.opening_dbs: set[DbKey] = set()

    def resolve_database(self, connection_id: str, database: str = "") -> str:
        primary = self.drivers.get(connection_id)
        if primary is None or not primary.supports_multi_database:
            return ""
        return database or primary.current_database()

    def get_driver(self, connection_id: str, database: str = "") -> DatabaseDriver | None:
        primary = self.drivers.get(connection_id)
        if primary is None:
            return None
        if not primary.supports_multi_database:
            return primary
        self.db_drivers.setdefault((connection_id, primary.current_database()), primary)
        db = database or primary.current_database()
        return self.db_drivers.get((connection_id, db))

    def pop_connection_state(self, connection_id: str) -> list[DatabaseDriver]:
        old_drivers: list[DatabaseDriver] = []
        primary = self.drivers.pop(connection_id, None)
        if primary is not None:
            old_drivers.append(primary)
        for key in [k for k in self.db_drivers if k[0] == connection_id]:
            old_drivers.append(self.db_drivers.pop(key))
        for key in [k for k in self.catalogs if k[0] == connection_id]:
            self.catalogs.pop(key, None)
        for key in [k for k in self.schema_objects if k[0] == connection_id]:
            self.schema_objects.pop(key, None)
        for key in [k for k in self.extended_objects if k[0] == connection_id]:
            self.extended_objects.pop(key, None)
        self.server_databases.pop(connection_id, None)
        return old_drivers

    def adopt_and_remove_database(
        self,
        connection_id: str,
        database: str,
    ) -> DatabaseDriver | None:
        """Remove a sibling database driver and transfer shared SSH tunnel ownership."""
        key = (connection_id, database)
        drv = self.db_drivers.pop(key, None)
        if drv is None:
            return None
        remaining = [v for k, v in self.db_drivers.items() if k[0] == connection_id]
        if remaining:
            remaining[0].adopt_tunnel(drv)
            if self.drivers.get(connection_id) is drv:
                self.drivers[connection_id] = remaining[0]
        self.catalogs.pop(key, None)
        self.schema_objects.pop(key, None)
        self.extended_objects.pop(key, None)
        return drv

    def partition_missing_databases(
        self,
        connection_id: str,
        open_entries: list[tuple[DbKey, DatabaseDriver]],
        databases: list[str],
    ) -> tuple[list[tuple[DbKey, DatabaseDriver]], list[tuple[DbKey, DatabaseDriver]]]:
        """Split open DB entries into kept/removed, keeping at least one entry alive."""
        if not databases:
            return open_entries, []
        valid_dbs = set(databases)
        kept = [(k, d) for k, d in open_entries if k[1] in valid_dbs]
        removed = [(k, d) for k, d in open_entries if k[1] not in valid_dbs]
        if not kept and open_entries:
            kept = open_entries[:1]
            removed = open_entries[1:]
        if removed and kept:
            surviving = kept[0][1]
            for _, drv in removed:
                surviving.adopt_tunnel(drv)
                if self.drivers.get(connection_id) is drv:
                    self.drivers[connection_id] = surviving
        return kept, removed

    def seed_catalog(
        self,
        db_key: DbKey,
        schema_map: dict[str, list[TableObject]],
    ) -> None:
        prev = self.catalogs.get(db_key)
        schema_tables: dict[str, dict[str, list[str]]] = {}
        schema_views: dict[str, dict[str, list[str]]] = {}
        tables: dict[str, list[str]] = {}
        views: dict[str, list[str]] = {}
        for s_name, objs in schema_map.items():
            prev_st = prev.schema_tables.get(s_name, {}) if prev else {}
            prev_sv = prev.schema_views.get(s_name, {}) if prev else {}
            st = schema_tables.setdefault(s_name, {})
            sv = schema_views.setdefault(s_name, {})
            for o in objs:
                if o.object_type == "table":
                    cols = prev_st.get(o.name, prev.tables.get(o.name, []) if prev else [])
                    st[o.name] = cols
                    tables[o.name] = cols
                else:
                    cols = prev_sv.get(o.name, prev.views.get(o.name, []) if prev else [])
                    sv[o.name] = cols
                    views[o.name] = cols
        self.catalogs[db_key] = SchemaCatalog(
            tables=tables,
            views=views,
            schemas=list(schema_map.keys()),
            foreign_keys=list(prev.foreign_keys) if prev else [],
            schema_tables=schema_tables,
            schema_views=schema_views,
        )

    async def introspect_driver(
        self,
        driver: DatabaseDriver,
    ) -> tuple[dict[str, list[TableObject]], dict[str, list[SchemaObject]]]:
        schema_names = await asyncio.to_thread(driver.list_schemas)
        schema_map: dict[str, list[TableObject]] = {}
        ext_map: dict[str, list[SchemaObject]] = {}
        for schema_name in schema_names:
            objs = await asyncio.to_thread(driver.list_objects, schema_name)
            schema_map[schema_name] = objs
            try:
                ext_objs = await asyncio.to_thread(driver.list_extended_objects, schema_name)
            except DatabaseError:
                ext_objs = []
            ext_map[schema_name] = ext_objs
        return schema_map, ext_map

    async def load_catalog_columns(
        self,
        db_key: DbKey,
        driver: DatabaseDriver,
        schema_map: dict[str, list[TableObject]],
    ) -> None:
        conn_id, _ = db_key
        prev = self.catalogs.get(db_key)
        tables: dict[str, list[str]] = {}
        views: dict[str, list[str]] = {}
        schema_tables: dict[str, dict[str, list[str]]] = {}
        schema_views: dict[str, dict[str, list[str]]] = {}
        fk_refs: list[ForeignKeyRef] = []
        seen_fks: set[tuple[str, str, str, str, str, str]] = set()
        for schema_name, objects in schema_map.items():
            try:
                all_cols = await asyncio.to_thread(driver.list_all_columns, schema_name)
            except DatabaseError:
                all_cols = {}
            try:
                all_fks = await asyncio.to_thread(driver.list_all_foreign_keys, schema_name)
            except DatabaseError:
                all_fks = {}
            st = schema_tables.setdefault(schema_name, {})
            sv = schema_views.setdefault(schema_name, {})
            for obj in objects:
                target = tables if obj.object_type == "table" else views
                scoped_target = st if obj.object_type == "table" else sv
                if obj.name in all_cols:
                    cols = all_cols[obj.name]
                elif prev is not None:
                    prev_scoped = (
                        prev.schema_tables if obj.object_type == "table" else prev.schema_views
                    ).get(schema_name, {})
                    prev_source = prev.tables if obj.object_type == "table" else prev.views
                    cols = list(prev_scoped.get(obj.name, prev_source.get(obj.name, [])))
                else:
                    cols = []
                scoped_target[obj.name] = cols
                target[obj.name] = cols
            for table_name, fks in all_fks.items():
                for fk in fks:
                    if not fk.ref_column:
                        continue
                    ref_schema = fk.ref_schema or schema_name
                    fk_key = (
                        schema_name,
                        table_name,
                        fk.column,
                        ref_schema,
                        fk.ref_table,
                        fk.ref_column,
                    )
                    if fk_key in seen_fks:
                        continue
                    seen_fks.add(fk_key)
                    fk_refs.append(
                        ForeignKeyRef(
                            table=table_name,
                            column=fk.column,
                            ref_table=fk.ref_table,
                            ref_column=fk.ref_column,
                            schema=schema_name,
                            ref_schema=ref_schema,
                        )
                    )
        still_active = conn_id in self.drivers and (
            not driver.supports_multi_database or db_key in self.db_drivers
        )
        if still_active:
            self.catalogs[db_key] = SchemaCatalog(
                tables=tables,
                views=views,
                schemas=list(schema_map.keys()),
                foreign_keys=fk_refs,
                schema_tables=schema_tables,
                schema_views=schema_views,
            )
