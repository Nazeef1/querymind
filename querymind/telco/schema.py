"""Table definitions of the four source systems. Each system is its own database with its own
naming habits, the way separately bought systems usually are: the same mobile number is
``crm.customers.mobile_no``, ``billing.subscriptions.service_no`` and ``network.sims.msisdn``."""

from __future__ import annotations

from sqlalchemy import Boolean, Column, Date, DateTime, Integer, MetaData, Numeric, String, Table, Text

SYSTEMS = ("crm", "billing", "network", "porting")

# ------------------------------------------------------------------------------------------ crm
crm = MetaData()

Table(
    "customers",
    crm,
    Column("customer_id", Integer, primary_key=True),
    Column("full_name", String(120), nullable=False),
    Column("ic_number", String(20), nullable=False),  # MyKad with dashes, or passport number
    Column("date_of_birth", Date, nullable=False),
    Column("gender", String(1), nullable=False),
    Column("nationality", String(40), nullable=False),
    Column("email", String(120)),
    Column("mobile_no", String(20), nullable=False),  # +60123456789
    Column("address_line", String(200), nullable=False),
    Column("city", String(60), nullable=False),
    Column("state", String(40), nullable=False),
    Column("postcode", String(5), nullable=False),
    Column("customer_since", Date, nullable=False),
    Column("status", String(20), nullable=False),
)

Table(
    "contact_history",
    crm,
    Column("contact_id", Integer, primary_key=True),
    Column("customer_id", Integer, nullable=False),
    Column("contact_at", DateTime, nullable=False),
    Column("channel", String(20), nullable=False),
    Column("reason", String(40), nullable=False),
    Column("outcome", String(20), nullable=False),
    Column("agent_id", String(10), nullable=False),
    Column("notes", Text),
)

Table(
    "consents",
    crm,
    Column("consent_id", Integer, primary_key=True),
    Column("customer_id", Integer, nullable=False),
    Column("consent_type", String(40), nullable=False),
    Column("granted", Boolean, nullable=False),
    Column("recorded_at", DateTime, nullable=False),
)

# -------------------------------------------------------------------------------------- billing
billing = MetaData()

Table(
    "plans",
    billing,
    Column("plan_code", String(10), primary_key=True),
    Column("plan_name", String(60), nullable=False),
    Column("plan_type", String(10), nullable=False),
    Column("monthly_fee", Numeric(8, 2), nullable=False),
    Column("data_gb", Integer, nullable=False),
)

Table(
    "accounts",
    billing,
    Column("account_no", String(12), primary_key=True),
    Column("id_no", String(20), nullable=False),  # IC without dashes
    Column("account_name", String(120), nullable=False),  # upper case
    Column("account_type", String(10), nullable=False),
    Column("opened_on", Date, nullable=False),
    Column("status", String(12), nullable=False),
    Column("credit_class", String(1), nullable=False),
)

Table(
    "subscriptions",
    billing,
    Column("subscription_id", Integer, primary_key=True),
    Column("account_no", String(12), nullable=False),
    Column("service_no", String(15), nullable=False),  # 0123456789
    Column("plan_code", String(10), nullable=False),
    Column("start_date", Date, nullable=False),
    Column("end_date", Date),
    Column("status", String(12), nullable=False),
)

Table(
    "invoices",
    billing,
    Column("invoice_no", String(20), primary_key=True),
    Column("account_no", String(12), nullable=False),
    Column("bill_period", Date, nullable=False),
    Column("issue_date", Date, nullable=False),
    Column("due_date", Date, nullable=False),
    Column("amount_due", Numeric(10, 2), nullable=False),
    Column("amount_paid", Numeric(10, 2), nullable=False),
    Column("status", String(16), nullable=False),
)

Table(
    "payments",
    billing,
    Column("payment_id", Integer, primary_key=True),
    Column("account_no", String(12), nullable=False),
    Column("invoice_no", String(20)),
    Column("paid_at", DateTime, nullable=False),
    Column("amount", Numeric(10, 2), nullable=False),
    Column("method", String(12), nullable=False),
    Column("payment_type", String(16), nullable=False),
)

# -------------------------------------------------------------------------------------- network
network = MetaData()

Table(
    "sims",
    network,
    Column("iccid", String(22), primary_key=True),
    Column("imsi", String(15), nullable=False),
    Column("msisdn", String(15), nullable=False),  # 60123456789
    Column("sim_type", String(10), nullable=False),
    Column("status", String(12), nullable=False),
    Column("activated_at", DateTime, nullable=False),
    Column("deactivated_at", DateTime),
)

Table(
    "sim_swaps",
    network,
    Column("swap_id", Integer, primary_key=True),
    Column("msisdn", String(15), nullable=False),
    Column("old_iccid", String(22), nullable=False),
    Column("new_iccid", String(22), nullable=False),
    Column("swapped_at", DateTime, nullable=False),
    Column("channel", String(12), nullable=False),
    Column("reason", String(16), nullable=False),
    Column("store_code", String(8)),
)

Table(
    "devices",
    network,
    Column("device_id", Integer, primary_key=True),
    Column("imei", String(15), nullable=False),
    Column("msisdn", String(15), nullable=False),
    Column("brand", String(20), nullable=False),
    Column("model", String(40), nullable=False),
    Column("first_seen", DateTime, nullable=False),
    Column("last_seen", DateTime, nullable=False),
)

Table(
    "activations",
    network,
    Column("activation_id", Integer, primary_key=True),
    Column("msisdn", String(15), nullable=False),
    Column("iccid", String(22), nullable=False),
    Column("activated_at", DateTime, nullable=False),
    Column("activation_type", String(14), nullable=False),
    Column("dealer_code", String(8), nullable=False),
)

# -------------------------------------------------------------------------------------- porting
porting = MetaData()

Table(
    "operators",
    porting,
    Column("operator_code", String(3), primary_key=True),
    Column("operator_name", String(40), nullable=False),
)

Table(
    "port_requests",
    porting,
    Column("port_ref", String(20), primary_key=True),
    Column("msisdn", String(20), nullable=False),  # +60 12-345 6789
    Column("direction", String(8), nullable=False),
    Column("donor_operator", String(3), nullable=False),
    Column("recipient_operator", String(3), nullable=False),
    Column("subscriber_id_no", String(20), nullable=False),  # as typed on the form
    Column("legacy_subscriber_id", String(14)),
    Column("requested_at", DateTime, nullable=False),
    Column("completed_at", DateTime),
    Column("status", String(10), nullable=False),
    Column("rejection_reason", String(24)),
)

METADATA: dict[str, MetaData] = {"crm": crm, "billing": billing, "network": network, "porting": porting}
