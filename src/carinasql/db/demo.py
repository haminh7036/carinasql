# Copyright (C) 2026 Minh Ha
# SPDX-License-Identifier: GPL-3.0-or-later
"""Sample SQLite database generator for `carinasql --demo`."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from platformdirs import user_data_dir

DEMO_SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    country TEXT NOT NULL DEFAULT 'VN',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    price REAL NOT NULL,
    in_stock INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id INTEGER NOT NULL,
    status TEXT NOT NULL,
    total REAL NOT NULL,
    notes TEXT,
    ordered_at TEXT NOT NULL,
    FOREIGN KEY (customer_id) REFERENCES customers(id) ON UPDATE CASCADE ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS order_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    product_id INTEGER NOT NULL,
    quantity INTEGER NOT NULL,
    unit_price REAL NOT NULL,
    FOREIGN KEY (order_id) REFERENCES orders(id) ON UPDATE CASCADE ON DELETE CASCADE,
    FOREIGN KEY (product_id) REFERENCES products(id) ON UPDATE CASCADE ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_orders_customer_status ON orders(customer_id, status);
CREATE INDEX IF NOT EXISTS idx_products_category ON products(category);
CREATE INDEX IF NOT EXISTS idx_order_items_order ON order_items(order_id);

CREATE VIEW IF NOT EXISTS v_order_summary AS
SELECT
    o.id AS order_id,
    c.name AS customer_name,
    c.country,
    o.status,
    o.total,
    o.ordered_at,
    COUNT(oi.id) AS item_count
FROM orders o
JOIN customers c ON c.id = o.customer_id
LEFT JOIN order_items oi ON oi.order_id = o.id
GROUP BY o.id, c.name, c.country, o.status, o.total, o.ordered_at;
"""


def default_demo_db_path() -> Path:
    return Path(user_data_dir("carinasql")) / "demo.db"


def ensure_demo_db(path: Path | None = None) -> Path:
    """Create a populated sample SQLite database if it does not already exist."""
    db_path = Path(path) if path is not None else default_demo_db_path()
    if db_path.exists() and db_path.stat().st_size > 0:
        return db_path

    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.executescript(DEMO_SCHEMA_SQL)

        customers = [
            ("An Nguyen", "an.nguyen@example.com", "VN", "2026-01-04"),
            ("Binh Tran", "binh.tran@example.com", "VN", "2026-01-12"),
            ("Chi Le", "chi.le@example.com", "SG", "2026-01-18"),
            ("Dung Pham", "dung.pham@example.com", "VN", "2026-02-02"),
            ("Elena Novak", "elena.novak@example.com", "DE", "2026-02-09"),
            ("Kenji Sato", "kenji.sato@example.com", "JP", "2026-02-20"),
            ("Linh Hoang", "linh.hoang@example.com", "VN", "2026-03-01"),
            ("Marcus Cole", "marcus.cole@example.com", "US", "2026-03-14"),
            ("Nadia Kim", "nadia.kim@example.com", "KR", "2026-03-22"),
            ("Quang Vo", "quang.vo@example.com", "VN", "2026-04-05"),
        ]
        conn.executemany(
            "INSERT INTO customers (name, email, country, created_at) VALUES (?, ?, ?, ?)",
            customers,
        )

        products = [
            ("KEY-65", "Mechanical Keyboard 65%", "peripherals", 119.0, 1),
            ("KEY-TKL", "Low Profile TKL Keyboard", "peripherals", 95.5, 1),
            ("MOU-ERG", "Vertical Wireless Mouse", "peripherals", 49.0, 1),
            ("MON-27Q", "27in 1440p IPS Monitor", "displays", 289.0, 1),
            ("MON-ARM", "Dual Gas-Spring Monitor Arm", "accessories", 74.0, 1),
            ("HUB-USB4", "USB4 Dock 10-in-1", "accessories", 129.0, 1),
            ("SSD-2T", "NVMe SSD 2TB", "storage", 145.0, 1),
            ("CAB-TB4", "Thunderbolt 4 Cable 2m", "accessories", 29.0, 1),
            ("MIC-USB", "Cardioid USB Microphone", "audio", 84.0, 0),
            ("HDP-STD", "Closed-Back Studio Headphones", "audio", 139.0, 1),
        ]
        conn.executemany(
            "INSERT INTO products (sku, name, category, price, in_stock) VALUES (?, ?, ?, ?, ?)",
            products,
        )

        orders = [
            (1, "paid", 168.0, "Leave at front desk", "2026-04-10"),
            (2, "paid", 289.0, None, "2026-04-12"),
            (3, "shipped", 203.0, "Express courier", "2026-04-15"),
            (4, "pending", 129.0, None, "2026-04-18"),
            (5, "paid", 384.5, "EU invoice requested", "2026-04-21"),
            (6, "shipped", 145.0, None, "2026-04-24"),
            (7, "cancelled", 84.0, "Out of stock", "2026-04-25"),
            (8, "paid", 197.0, None, "2026-04-28"),
            (9, "pending", 213.0, "Gift wrap", "2026-05-02"),
            (10, "paid", 258.0, None, "2026-05-04"),
            (1, "shipped", 29.0, None, "2026-05-06"),
            (2, "paid", 139.0, None, "2026-05-08"),
            (3, "pending", 119.0, "Confirm phone before delivery", "2026-05-10"),
            (5, "paid", 174.0, None, "2026-05-12"),
            (8, "shipped", 289.0, None, "2026-05-15"),
        ]
        conn.executemany(
            "INSERT INTO orders (customer_id, status, total, notes, ordered_at) VALUES (?, ?, ?, ?, ?)",
            orders,
        )

        order_items = [
            (1, 1, 1, 119.0),
            (1, 3, 1, 49.0),
            (2, 4, 1, 289.0),
            (3, 6, 1, 129.0),
            (3, 5, 1, 74.0),
            (4, 6, 1, 129.0),
            (5, 4, 1, 289.0),
            (5, 2, 1, 95.5),
            (6, 7, 1, 145.0),
            (7, 9, 1, 84.0),
            (8, 3, 1, 49.0),
            (8, 5, 2, 74.0),
            (9, 5, 1, 74.0),
            (9, 10, 1, 139.0),
            (10, 6, 2, 129.0),
            (11, 8, 1, 29.0),
            (12, 10, 1, 139.0),
            (13, 1, 1, 119.0),
            (14, 7, 1, 145.0),
            (14, 8, 1, 29.0),
            (15, 4, 1, 289.0),
        ]
        conn.executemany(
            "INSERT INTO order_items (order_id, product_id, quantity, unit_price) VALUES (?, ?, ?, ?)",
            order_items,
        )
        conn.commit()
    finally:
        conn.close()
    return db_path
