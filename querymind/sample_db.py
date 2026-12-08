"""Deterministic synthetic e-commerce dataset ("Northwind-style", generated from a fixed seed).

13 tables covering customers, catalog, orders, payments, reviews, marketing and support so that
schema retrieval actually has to choose between tables.
"""

from __future__ import annotations

import random
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    Engine,
    ForeignKey,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    Text,
    text,
)

metadata = MetaData()

regions = Table(
    "regions",
    metadata,
    Column("region_id", Integer, primary_key=True),
    Column("name", String(60), nullable=False),
    Column("country", String(60), nullable=False),
)

customers = Table(
    "customers",
    metadata,
    Column("customer_id", Integer, primary_key=True),
    Column("first_name", String(60), nullable=False),
    Column("last_name", String(60), nullable=False),
    Column("email", String(120), nullable=False, unique=True),
    Column("city", String(60), nullable=False),
    Column("region_id", Integer, ForeignKey("regions.region_id"), nullable=False),
    Column("segment", String(20), nullable=False),
    Column("signup_date", Date, nullable=False),
    Column("is_active", Boolean, nullable=False),
)

suppliers = Table(
    "suppliers",
    metadata,
    Column("supplier_id", Integer, primary_key=True),
    Column("name", String(80), nullable=False),
    Column("country", String(60), nullable=False),
    Column("rating", Numeric(2, 1), nullable=False),
)

categories = Table(
    "categories",
    metadata,
    Column("category_id", Integer, primary_key=True),
    Column("name", String(60), nullable=False),
    Column("parent_category_id", Integer, ForeignKey("categories.category_id"), nullable=True),
)

products = Table(
    "products",
    metadata,
    Column("product_id", Integer, primary_key=True),
    Column("name", String(120), nullable=False),
    Column("sku", String(20), nullable=False, unique=True),
    Column("category_id", Integer, ForeignKey("categories.category_id"), nullable=False),
    Column("supplier_id", Integer, ForeignKey("suppliers.supplier_id"), nullable=False),
    Column("unit_price", Numeric(10, 2), nullable=False),
    Column("unit_cost", Numeric(10, 2), nullable=False),
    Column("launched_on", Date, nullable=False),
    Column("is_discontinued", Boolean, nullable=False),
)

marketing_campaigns = Table(
    "marketing_campaigns",
    metadata,
    Column("campaign_id", Integer, primary_key=True),
    Column("name", String(80), nullable=False),
    Column("channel", String(20), nullable=False),
    Column("start_date", Date, nullable=False),
    Column("end_date", Date, nullable=False),
    Column("budget", Numeric(12, 2), nullable=False),
)

orders = Table(
    "orders",
    metadata,
    Column("order_id", Integer, primary_key=True),
    Column("customer_id", Integer, ForeignKey("customers.customer_id"), nullable=False),
    Column("order_date", Date, nullable=False),
    Column("status", String(20), nullable=False),
    Column("channel", String(20), nullable=False),
    Column("shipping_cost", Numeric(8, 2), nullable=False),
    Column("campaign_id", Integer, ForeignKey("marketing_campaigns.campaign_id"), nullable=True),
)

order_items = Table(
    "order_items",
    metadata,
    Column("order_item_id", Integer, primary_key=True),
    Column("order_id", Integer, ForeignKey("orders.order_id"), nullable=False),
    Column("product_id", Integer, ForeignKey("products.product_id"), nullable=False),
    Column("quantity", Integer, nullable=False),
    Column("unit_price", Numeric(10, 2), nullable=False),
    Column("discount_pct", Numeric(5, 2), nullable=False),
)

payments = Table(
    "payments",
    metadata,
    Column("payment_id", Integer, primary_key=True),
    Column("order_id", Integer, ForeignKey("orders.order_id"), nullable=False),
    Column("paid_at", DateTime, nullable=False),
    Column("method", String(20), nullable=False),
    Column("amount", Numeric(12, 2), nullable=False),
)

reviews = Table(
    "reviews",
    metadata,
    Column("review_id", Integer, primary_key=True),
    Column("product_id", Integer, ForeignKey("products.product_id"), nullable=False),
    Column("customer_id", Integer, ForeignKey("customers.customer_id"), nullable=False),
    Column("rating", Integer, nullable=False),
    Column("review_date", Date, nullable=False),
    Column("comment", Text, nullable=True),
)

employees = Table(
    "employees",
    metadata,
    Column("employee_id", Integer, primary_key=True),
    Column("full_name", String(120), nullable=False),
    Column("role", String(30), nullable=False),
    Column("region_id", Integer, ForeignKey("regions.region_id"), nullable=False),
    Column("manager_id", Integer, ForeignKey("employees.employee_id"), nullable=True),
    Column("hire_date", Date, nullable=False),
    Column("salary", Numeric(10, 2), nullable=False),
)

support_tickets = Table(
    "support_tickets",
    metadata,
    Column("ticket_id", Integer, primary_key=True),
    Column("customer_id", Integer, ForeignKey("customers.customer_id"), nullable=False),
    Column("order_id", Integer, ForeignKey("orders.order_id"), nullable=True),
    Column("assigned_employee_id", Integer, ForeignKey("employees.employee_id"), nullable=False),
    Column("opened_at", DateTime, nullable=False),
    Column("closed_at", DateTime, nullable=True),
    Column("priority", String(10), nullable=False),
    Column("category", String(20), nullable=False),
    Column("satisfaction_score", Integer, nullable=True),
)

inventory = Table(
    "inventory",
    metadata,
    Column("inventory_id", Integer, primary_key=True),
    Column("product_id", Integer, ForeignKey("products.product_id"), nullable=False),
    Column("warehouse", String(30), nullable=False),
    Column("quantity_on_hand", Integer, nullable=False),
    Column("reorder_level", Integer, nullable=False),
    Column("last_restocked_on", Date, nullable=False),
)

# ---------------------------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------------------------

START = date(2023, 1, 1)
END = date(2025, 12, 31)

REGIONS = [
    ("Northeast", "United States", ["New York", "Boston", "Philadelphia"]),
    ("West Coast", "United States", ["San Francisco", "Seattle", "Los Angeles"]),
    ("Midwest", "United States", ["Chicago", "Minneapolis", "Detroit"]),
    ("South", "United States", ["Austin", "Atlanta", "Miami"]),
    ("Ontario", "Canada", ["Toronto", "Ottawa"]),
    ("British Columbia", "Canada", ["Vancouver", "Victoria"]),
    ("England", "United Kingdom", ["London", "Manchester", "Bristol"]),
    ("Bavaria", "Germany", ["Munich", "Nuremberg"]),
    ("Ile-de-France", "France", ["Paris", "Versailles"]),
    ("Karnataka", "India", ["Bengaluru", "Mysuru"]),
    ("Maharashtra", "India", ["Mumbai", "Pune"]),
    ("New South Wales", "Australia", ["Sydney", "Newcastle"]),
]
REGION_WEIGHTS = [14, 16, 10, 12, 6, 4, 9, 5, 5, 7, 7, 5]

FIRST_NAMES = (
    "Aarav Aisha Alex Amelia Ana Arjun Ben Carlos Chloe Daniel Diya Elena Emma Ethan Fatima Felix Grace "
    "Hana Hugo Isabel Ivan Jack James Julia Kabir Kai Laura Leo Liam Lucas Maya Meera Mia Noah Nora "
    "Olivia Omar Priya Rahul Riya Rohan Sara Sofia Tom Uma Victor Wei Yusuf Zara Zoe"
).split()
LAST_NAMES = (
    "Anderson Bauer Brown Chen Costa Dubois Evans Fischer Garcia Gupta Hall Ito Iyer Jones Kapoor Khan "
    "Kim Lee Lopez Martin Mehta Miller Moreau Muller Nair Nguyen Patel Reddy Rossi Sato Schmidt Shah "
    "Silva Singh Smith Taylor Thomas Walker Wang Wilson Young"
).split()

CATEGORY_TREE = {
    "Electronics": {
        "Headphones": ["Wireless Headphones", "Noise-Cancelling Earbuds", "Studio Monitors Headset"],
        "Smart Home": ["Smart Plug", "Video Doorbell", "Smart Thermostat", "Mesh Wi-Fi Router"],
        "Wearables": ["Fitness Tracker", "Smartwatch", "Sleep Band"],
        "Computer Accessories": ["Mechanical Keyboard", "Wireless Mouse", "USB-C Hub", "4K Webcam"],
    },
    "Home & Kitchen": {
        "Cookware": ["Cast Iron Skillet", "Nonstick Pan Set", "Dutch Oven", "Chef Knife"],
        "Coffee & Tea": ["Pour-Over Kettle", "Burr Grinder", "Espresso Machine", "French Press"],
        "Bedding": ["Linen Duvet Cover", "Memory Foam Pillow", "Weighted Blanket"],
    },
    "Sports & Outdoors": {
        "Camping": ["Ultralight Tent", "Down Sleeping Bag", "Camp Stove", "Headlamp"],
        "Fitness": ["Yoga Mat", "Adjustable Dumbbells", "Resistance Bands", "Jump Rope"],
        "Cycling": ["Bike Helmet", "Bike Light Set", "Cycling Gloves"],
    },
    "Books": {
        "Fiction": ["Mystery Novel", "Sci-Fi Anthology", "Historical Saga"],
        "Technology": ["Python Handbook", "Data Engineering Guide", "Systems Design Primer"],
        "Cooking": ["Weeknight Recipes", "Baking Fundamentals"],
    },
    "Beauty": {
        "Skincare": ["Vitamin C Serum", "Daily Moisturizer", "Mineral Sunscreen"],
        "Hair Care": ["Argan Oil Shampoo", "Ionic Hair Dryer"],
    },
    "Toys": {
        "Building Sets": ["Brick Starter Kit", "Robotics Kit", "Marble Run"],
        "Board Games": ["Strategy Board Game", "Party Card Game", "Cooperative Puzzle Game"],
    },
}
PRICE_RANGE = {
    "Electronics": (25, 400),
    "Home & Kitchen": (15, 320),
    "Sports & Outdoors": (12, 380),
    "Books": (9, 55),
    "Beauty": (8, 120),
    "Toys": (12, 150),
}
ADJECTIVES = (
    "Aurora Summit Nova Atlas Ember Harbor Pulse Terra Vertex Zephyr Orbit Cedar Lumen Strata".split()
)

SUPPLIERS = [
    ("Shenzhen Brightline Electronics", "China"),
    ("Pacific Audio Works", "Taiwan"),
    ("Nordic Home Goods", "Sweden"),
    ("Kraftwerk Kitchen GmbH", "Germany"),
    ("Trailhead Outfitters Supply", "United States"),
    ("Maple Leaf Publishing", "Canada"),
    ("Lotus Beauty Labs", "South Korea"),
    ("Bharat Textiles", "India"),
    ("Playforge Toys", "Denmark"),
    ("Iberia Ceramics", "Spain"),
    ("Kanto Precision", "Japan"),
    ("Andes Sports Co", "Chile"),
]

WAREHOUSES = ["Newark", "Reno", "Toronto", "Leipzig", "Pune", "Sydney"]
ORDER_STATUSES = (
    (["delivered"] * 78) + (["shipped"] * 6) + (["pending"] * 3) + (["cancelled"] * 7) + (["returned"] * 6)
)
ORDER_CHANNELS = (["web"] * 50) + (["mobile"] * 38) + (["marketplace"] * 12)
PAYMENT_METHODS = (["card"] * 62) + (["paypal"] * 22) + (["bank_transfer"] * 8) + (["gift_card"] * 8)
SEGMENTS = (["consumer"] * 80) + (["small_business"] * 15) + (["enterprise"] * 5)
TICKET_CATEGORIES = (
    (["shipping"] * 35)
    + (["refund"] * 20)
    + (["product_defect"] * 18)
    + (["account"] * 12)
    + (["billing"] * 15)
)
PRIORITIES = (["low"] * 35) + (["medium"] * 40) + (["high"] * 20) + (["urgent"] * 5)
COMMENTS = {
    1: ["Broke after a week.", "Not as described.", "Very disappointed."],
    2: ["Below expectations.", "Feels cheap.", "Had to contact support."],
    3: ["It's okay.", "Does the job.", "Average quality for the price."],
    4: ["Good value.", "Works well.", "Happy with it overall."],
    5: ["Excellent!", "Exceeded expectations.", "Would buy again."],
}


def _money(x: float) -> Decimal:
    return Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _rand_date(rng: random.Random, start: date, end: date) -> date:
    return start + timedelta(days=rng.randint(0, (end - start).days))


def _day_weights() -> tuple[list[date], list[float]]:
    days, weights = [], []
    d = START
    while d <= END:
        growth = 1.0 + 0.35 * (d.year - START.year) + 0.03 * (d.month - 1) / 12
        season = {11: 1.6, 12: 1.9, 1: 0.8, 2: 0.85, 7: 1.1}.get(d.month, 1.0)
        weekend = 1.15 if d.weekday() >= 5 else 1.0
        days.append(d)
        weights.append(growth * season * weekend)
        d += timedelta(days=1)
    return days, weights


def generate(scale: float = 1.0, seed: int = 42) -> dict[str, list[dict]]:
    rng = random.Random(seed)
    data: dict[str, list[dict]] = {t: [] for t in metadata.tables}

    for i, (name, country, _cities) in enumerate(REGIONS, start=1):
        data["regions"].append({"region_id": i, "name": name, "country": country})

    for i, (name, country) in enumerate(SUPPLIERS, start=1):
        data["suppliers"].append(
            {
                "supplier_id": i,
                "name": name,
                "country": country,
                "rating": _money(rng.uniform(3.0, 5.0)).quantize(Decimal("0.1")),
            }
        )

    # Categories (top level first, then children)
    cat_id = 0
    leaf_categories: list[tuple[int, str, list[str]]] = []
    for top, children in CATEGORY_TREE.items():
        cat_id += 1
        top_id = cat_id
        data["categories"].append({"category_id": top_id, "name": top, "parent_category_id": None})
        for child, nouns in children.items():
            cat_id += 1
            data["categories"].append({"category_id": cat_id, "name": child, "parent_category_id": top_id})
            leaf_categories.append((cat_id, top, nouns))

    # Products
    product_quality: dict[int, float] = {}
    product_popularity: list[float] = []
    pid = 0
    for leaf_id, top, nouns in leaf_categories:
        lo, hi = PRICE_RANGE[top]
        for noun in nouns:
            for adj in rng.sample(ADJECTIVES, k=max(1, round(3 * scale))):
                pid += 1
                price = _money(rng.uniform(lo, hi))
                cost = _money(float(price) * rng.uniform(0.35, 0.7))
                data["products"].append(
                    {
                        "product_id": pid,
                        "name": f"{adj} {noun}",
                        "sku": f"SKU-{pid:05d}",
                        "category_id": leaf_id,
                        "supplier_id": rng.randint(1, len(SUPPLIERS)),
                        "unit_price": price,
                        "unit_cost": cost,
                        "launched_on": _rand_date(rng, date(2021, 1, 1), date(2025, 6, 30)),
                        "is_discontinued": rng.random() < 0.08,
                    }
                )
                product_quality[pid] = rng.uniform(2.6, 4.9)
                product_popularity.append(rng.paretovariate(1.6))
    product_ids = [p["product_id"] for p in data["products"]]
    product_by_id = {p["product_id"]: p for p in data["products"]}

    # Customers
    n_customers = int(2500 * scale)
    for cid in range(1, n_customers + 1):
        region_idx = rng.choices(range(len(REGIONS)), weights=REGION_WEIGHTS)[0]
        first, last = rng.choice(FIRST_NAMES), rng.choice(LAST_NAMES)
        data["customers"].append(
            {
                "customer_id": cid,
                "first_name": first,
                "last_name": last,
                "email": f"{first}.{last}.{cid}@example.com".lower(),
                "city": rng.choice(REGIONS[region_idx][2]),
                "region_id": region_idx + 1,
                "segment": rng.choice(SEGMENTS),
                "signup_date": _rand_date(rng, date(2022, 1, 1), date(2025, 11, 30)),
                "is_active": rng.random() < 0.88,
            }
        )
    customer_activity = [rng.paretovariate(1.3) for _ in range(n_customers)]

    # Marketing campaigns: two per quarter
    camp_id = 0
    for year in (2023, 2024, 2025):
        for q in range(4):
            for j, channel in enumerate(rng.sample(["email", "social", "search", "affiliate"], k=2)):
                camp_id += 1
                start = date(year, q * 3 + 1, 1) + timedelta(days=rng.randint(0, 40) + j * 10)
                end = start + timedelta(days=rng.randint(10, 35))
                season = ["Winter", "Spring", "Summer", "Holiday"][q]
                data["marketing_campaigns"].append(
                    {
                        "campaign_id": camp_id,
                        "name": f"{season} {year} {channel.title()} Push",
                        "channel": channel,
                        "start_date": start,
                        "end_date": end,
                        "budget": _money(rng.uniform(8_000, 60_000)),
                    }
                )
    campaigns = data["marketing_campaigns"]

    # Orders, items, payments, reviews
    days, day_w = _day_weights()
    n_orders = int(15000 * scale)
    order_dates = sorted(rng.choices(days, weights=day_w, k=n_orders))
    item_id = pay_id = review_id = 0
    reviewed: set[tuple[int, int]] = set()
    for oid, odate in enumerate(order_dates, start=1):
        cust = data["customers"][rng.choices(range(n_customers), weights=customer_activity)[0]]
        if cust["signup_date"] > odate:
            # keep orders after signup: shift signup earlier for realism
            cust["signup_date"] = odate - timedelta(days=rng.randint(0, 60))
        status = rng.choice(ORDER_STATUSES)
        if odate > END - timedelta(days=10) and status == "delivered":
            status = rng.choice(["shipped", "pending"])
        active_campaigns = [c for c in campaigns if c["start_date"] <= odate <= c["end_date"]]
        campaign_id = (
            rng.choice(active_campaigns)["campaign_id"] if active_campaigns and rng.random() < 0.35 else None
        )
        shipping = _money(rng.choice([0, 0, 4.99, 7.99, 12.5]))
        data["orders"].append(
            {
                "order_id": oid,
                "customer_id": cust["customer_id"],
                "order_date": odate,
                "status": status,
                "channel": rng.choice(ORDER_CHANNELS),
                "shipping_cost": shipping,
                "campaign_id": campaign_id,
            }
        )
        total = Decimal("0")
        n_items = rng.choices([1, 2, 3, 4], weights=[50, 30, 14, 6])[0]
        for prod_id in set(rng.choices(product_ids, weights=product_popularity, k=n_items)):
            item_id += 1
            qty = rng.choices([1, 2, 3, 5], weights=[70, 20, 8, 2])[0]
            discount = Decimal(rng.choice([0, 0, 0, 0, 5, 10, 15, 20]))
            price = product_by_id[prod_id]["unit_price"]
            data["order_items"].append(
                {
                    "order_item_id": item_id,
                    "order_id": oid,
                    "product_id": prod_id,
                    "quantity": qty,
                    "unit_price": price,
                    "discount_pct": discount,
                }
            )
            total += price * qty * (1 - discount / 100)
            if (
                status == "delivered"
                and rng.random() < 0.3
                and (cust["customer_id"], prod_id) not in reviewed
            ):
                reviewed.add((cust["customer_id"], prod_id))
                review_id += 1
                rating = max(1, min(5, round(rng.gauss(product_quality[prod_id], 0.9))))
                data["reviews"].append(
                    {
                        "review_id": review_id,
                        "product_id": prod_id,
                        "customer_id": cust["customer_id"],
                        "rating": rating,
                        "review_date": min(END, odate + timedelta(days=rng.randint(4, 40))),
                        "comment": rng.choice(COMMENTS[rating]) if rng.random() < 0.7 else None,
                    }
                )
        if status != "cancelled":
            amount = _money(float(total + shipping))
            paid_at = datetime.combine(odate, datetime.min.time()) + timedelta(minutes=rng.randint(0, 2880))
            if rng.random() < 0.05 and amount > 40:
                gift = _money(rng.choice([10, 20, 25]))
                pay_id += 1
                data["payments"].append(
                    {
                        "payment_id": pay_id,
                        "order_id": oid,
                        "paid_at": paid_at,
                        "method": "gift_card",
                        "amount": gift,
                    }
                )
                pay_id += 1
                data["payments"].append(
                    {
                        "payment_id": pay_id,
                        "order_id": oid,
                        "paid_at": paid_at,
                        "method": "card",
                        "amount": amount - gift,
                    }
                )
            else:
                pay_id += 1
                data["payments"].append(
                    {
                        "payment_id": pay_id,
                        "order_id": oid,
                        "paid_at": paid_at,
                        "method": rng.choice(PAYMENT_METHODS),
                        "amount": amount,
                    }
                )

    # Employees (support org): one lead per region group plus agents
    emp_id = 0
    leads: dict[int, int] = {}
    for region_id in range(1, len(REGIONS) + 1):
        emp_id += 1
        leads[region_id] = emp_id
        data["employees"].append(
            {
                "employee_id": emp_id,
                "full_name": f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}",
                "role": "team_lead",
                "region_id": region_id,
                "manager_id": None,
                "hire_date": _rand_date(rng, date(2018, 1, 1), date(2021, 12, 31)),
                "salary": _money(rng.uniform(85_000, 120_000)),
            }
        )
    for region_id in range(1, len(REGIONS) + 1):
        for _ in range(rng.randint(2, 5)):
            emp_id += 1
            senior = rng.random() < 0.3
            data["employees"].append(
                {
                    "employee_id": emp_id,
                    "full_name": f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}",
                    "role": "senior_support_agent" if senior else "support_agent",
                    "region_id": region_id,
                    "manager_id": leads[region_id],
                    "hire_date": _rand_date(rng, date(2019, 1, 1), date(2025, 6, 30)),
                    "salary": _money(rng.uniform(62_000, 80_000) if senior else rng.uniform(42_000, 60_000)),
                }
            )
    agents_by_region: dict[int, list[int]] = {}
    for e in data["employees"]:
        if e["role"] != "team_lead":
            agents_by_region.setdefault(e["region_id"], []).append(e["employee_id"])

    # Support tickets
    n_tickets = int(2600 * scale)
    order_rows = data["orders"]
    for tid in range(1, n_tickets + 1):
        order = rng.choice(order_rows) if rng.random() < 0.8 else None
        cust_id = order["customer_id"] if order else rng.randint(1, n_customers)
        cust = data["customers"][cust_id - 1]
        base_day = (
            order["order_date"] + timedelta(days=rng.randint(1, 20)) if order else _rand_date(rng, START, END)
        )
        base_day = min(base_day, END)
        opened = datetime.combine(base_day, datetime.min.time()) + timedelta(minutes=rng.randint(0, 1439))
        priority = rng.choice(PRIORITIES)
        closed = None
        if rng.random() < 0.9:
            hours = {"urgent": 6, "high": 20, "medium": 40, "low": 70}[priority] * rng.uniform(0.3, 2.5)
            closed = opened + timedelta(hours=hours)
        score = None
        if closed and rng.random() < 0.7:
            score = max(1, min(5, round(rng.gauss(3.9 if priority in ("low", "medium") else 3.4, 1.0))))
        data["support_tickets"].append(
            {
                "ticket_id": tid,
                "customer_id": cust_id,
                "order_id": order["order_id"] if order else None,
                "assigned_employee_id": rng.choice(agents_by_region[cust["region_id"]]),
                "opened_at": opened,
                "closed_at": closed,
                "priority": priority,
                "category": rng.choice(TICKET_CATEGORIES),
                "satisfaction_score": score,
            }
        )

    # Inventory: each product stocked in 1-3 warehouses
    inv_id = 0
    for prod in data["products"]:
        for wh in rng.sample(WAREHOUSES, k=rng.randint(1, 3)):
            inv_id += 1
            data["inventory"].append(
                {
                    "inventory_id": inv_id,
                    "product_id": prod["product_id"],
                    "warehouse": wh,
                    "quantity_on_hand": 0
                    if prod["is_discontinued"] and rng.random() < 0.6
                    else rng.randint(0, 400),
                    "reorder_level": rng.choice([20, 25, 40, 50, 75]),
                    "last_restocked_on": _rand_date(rng, date(2025, 6, 1), END),
                }
            )
    return data


def _batches(rows: list[dict], size: int = 5000) -> Iterable[list[dict]]:
    for i in range(0, len(rows), size):
        yield rows[i : i + size]


def create_and_seed(
    engine: Engine, scale: float = 1.0, seed: int = 42, reader_role: str | None = None
) -> dict[str, int]:
    """Drop and recreate the sample schema, load generated data and return row counts per table."""
    data = generate(scale=scale, seed=seed)
    metadata.drop_all(engine)
    metadata.create_all(engine)
    with engine.begin() as conn:
        for table in metadata.sorted_tables:
            for batch in _batches(data[table.name]):
                conn.execute(table.insert(), batch)
        if engine.dialect.name == "postgresql" and reader_role:
            exists = conn.execute(
                text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": reader_role}
            ).first()
            if exists:
                conn.execute(text(f'GRANT SELECT ON ALL TABLES IN SCHEMA public TO "{reader_role}"'))
    return {name: len(rows) for name, rows in data.items()}
