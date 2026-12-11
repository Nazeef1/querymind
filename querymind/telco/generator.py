"""Deterministic synthetic data for the telco demo (fixed seed).

About 5,000 people and 8,000 mobile lines over twelve months, spread over four source systems that
disagree on formats: the same number is ``+60123456789`` in CRM, ``0123456789`` in billing,
``60123456789`` in the network inventory and ``+60 12-345 6789`` in porting. Billing stores ICs
without dashes, porting keeps legacy subscriber ids, and some customers exist twice in CRM.

Three stories are planted for the demo (SIM swap then port-out within 48 hours, a port-out rejected
for an unpaid balance, a duplicate CRM record), and the generator keeps the ground truth of which
records belong to the same person so identity matching can be scored.

The home operator and every other operator are fictional; so are all people, numbers and addresses.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal

from .identifiers import (
    STATE_PB_CODES,
    luhn_digit,
    msisdn_billing,
    msisdn_crm,
    msisdn_network,
    msisdn_porting,
    norm_ic,
)

START = date(2025, 12, 1)
END = date(2026, 11, 30)
REFERENCE_DATE = END
LEGACY_CUTOVER = date(2019, 7, 1)  # lines older than this still carry an id from the old system

HOME_OPERATOR = "MRB"
OPERATORS = [
    ("MRB", "Merbok Mobile"),
    ("KNR", "Kenari Telecom"),
    ("TIU", "Tiung Mobile"),
    ("HLG", "Helang Cellular"),
    ("BYN", "Bayan Connect"),
]
OTHER_OPERATORS = [code for code, _ in OPERATORS if code != HOME_OPERATOR]

PLANS = [
    # code, name, type, monthly fee, data GB (999 = unlimited)
    ("PP38", "Merbok Postpaid 38", "postpaid", "38.00", 20),
    ("PP58", "Merbok Postpaid 58", "postpaid", "58.00", 60),
    ("PP88", "Merbok Postpaid 88", "postpaid", "88.00", 999),
    ("PP128", "Merbok Postpaid 128", "postpaid", "128.00", 999),
    ("PPSUP", "Supplementary Line", "postpaid", "20.00", 10),
    ("PR15", "Prepaid Lite", "prepaid", "15.00", 5),
    ("PR30", "Prepaid 30", "prepaid", "30.00", 30),
    ("PR45", "Prepaid Unlimited", "prepaid", "45.00", 999),
]
PLAN_FEE = {p[0]: Decimal(p[3]) for p in PLANS}

STATES: list[tuple[str, int, list[tuple[str, str]]]] = [
    # state, population weight, [(city, postcode prefix)]
    (
        "Selangor",
        26,
        [
            ("Shah Alam", "40"),
            ("Petaling Jaya", "46"),
            ("Subang Jaya", "47"),
            ("Klang", "41"),
            ("Kajang", "43"),
        ],
    ),
    ("WP Kuala Lumpur", 12, [("Kuala Lumpur", "5")]),
    ("Johor", 12, [("Johor Bahru", "80"), ("Batu Pahat", "83"), ("Muar", "84"), ("Kluang", "86")]),
    ("Perak", 7, [("Ipoh", "30"), ("Taiping", "34")]),
    ("Pulau Pinang", 6, [("George Town", "10"), ("Bukit Mertajam", "14")]),
    ("Sabah", 6, [("Kota Kinabalu", "88")]),
    ("Sarawak", 6, [("Kuching", "93"), ("Miri", "98")]),
    ("Kedah", 5, [("Alor Setar", "05"), ("Sungai Petani", "08")]),
    ("Kelantan", 4, [("Kota Bharu", "15")]),
    ("Pahang", 4, [("Kuantan", "25")]),
    ("Negeri Sembilan", 3, [("Seremban", "70")]),
    ("Terengganu", 3, [("Kuala Terengganu", "20")]),
    ("Melaka", 3, [("Melaka", "75")]),
    ("Perlis", 1, [("Kangar", "01")]),
    ("WP Putrajaya", 1, [("Putrajaya", "62")]),
    ("WP Labuan", 1, [("Labuan", "87")]),
]

MALAY_M = [
    "Muhammad Hafiz",
    "Ahmad Faizal",
    "Muhammad Amir",
    "Mohd Rizal",
    "Syafiq",
    "Haziq",
    "Firdaus",
    "Khairul Anuar",
    "Zulkifli",
    "Hakim",
    "Irfan",
    "Iskandar",
    "Nazri",
    "Shahrul Nizam",
    "Aiman",
    "Danial",
    "Farhan",
    "Muhammad Aliff",
    "Azman",
    "Ahmad Syukri",
]
MALAY_F = [
    "Nur Aisyah",
    "Siti Aminah",
    "Nurul Huda",
    "Farah",
    "Nadia",
    "Syazwani",
    "Nur Aina",
    "Hidayah",
    "Liyana",
    "Amira",
    "Nur Izzati",
    "Nor Azlina",
    "Rohani",
    "Zarina",
    "Hanis",
    "Balqis",
    "Athirah",
    "Nur Sofea",
    "Siti Khadijah",
    "Nurul Ain",
]
MALAY_FATHER = [
    "Abdullah",
    "Ismail",
    "Ibrahim",
    "Hassan",
    "Hussein",
    "Abdul Rahman",
    "Razak",
    "Yusof",
    "Osman",
    "Kamal",
    "Salleh",
    "Ahmad",
    "Omar",
    "Rashid",
    "Abdul Aziz",
    "Hamid",
    "Latif",
    "Mansor",
    "Daud",
    "Jamil",
]
CHINESE_SURNAME = [
    "Tan",
    "Lim",
    "Lee",
    "Ng",
    "Wong",
    "Chan",
    "Ong",
    "Teh",
    "Goh",
    "Chong",
    "Yap",
    "Foo",
    "Low",
    "Khoo",
    "Cheah",
    "Liew",
    "Chin",
    "Lau",
    "Yeoh",
    "Koh",
]
CHINESE_M = [
    "Wei Ming",
    "Chee Keong",
    "Kok Wai",
    "Jun Hao",
    "Zhi Hao",
    "Wei Jie",
    "Kah Seng",
    "Boon Hock",
    "Yong Sheng",
    "Jia Le",
    "Chun Kit",
    "Soon Huat",
]
CHINESE_F = [
    "Mei Ling",
    "Hui Min",
    "Siew Lan",
    "Pei Shan",
    "Xin Yi",
    "Li Ying",
    "Jia Hui",
    "Wai Yee",
    "Shu Fen",
    "Kar Mun",
    "Su Ling",
    "Yee Ting",
]
ENGLISH_M = ["Jason", "Kelvin", "Alvin", "Daniel", "Steven", "Marcus"]
ENGLISH_F = ["Michelle", "Grace", "Vivian", "Jessica", "Joanne", "Rachel"]
INDIAN_M = [
    "Rajesh",
    "Suresh",
    "Arun",
    "Ganesh",
    "Vikram",
    "Prakash",
    "Murali",
    "Saravanan",
    "Thinesh",
    "Kumaresan",
    "Dinesh",
    "Bala",
]
INDIAN_F = [
    "Priya",
    "Kavitha",
    "Lakshmi",
    "Devi",
    "Shalini",
    "Revathi",
    "Anitha",
    "Malar",
    "Thivya",
    "Sangeetha",
    "Kalaivani",
    "Meena",
]
INDIAN_FATHER = [
    "Subramaniam",
    "Krishnan",
    "Muniandy",
    "Ramasamy",
    "Arumugam",
    "Perumal",
    "Govindasamy",
    "Raju",
    "Nadarajah",
    "Velu",
    "Sivalingam",
    "Maniam",
]
FOREIGN = [
    ("Nguyen Van An", "M", "Vietnam"),
    ("Rina Wulandari", "F", "Indonesia"),
    ("Mohammed Rahim Uddin", "M", "Bangladesh"),
    ("Dewi Lestari", "F", "Indonesia"),
    ("Ram Bahadur Thapa", "M", "Nepal"),
    ("Maria Santos", "F", "Philippines"),
    ("Aung Kyaw Min", "M", "Myanmar"),
    ("Tran Thi Hoa", "F", "Vietnam"),
]
STREETS = [
    "Mawar",
    "Melati",
    "Kenanga",
    "Cempaka",
    "Seroja",
    "Teratai",
    "Dahlia",
    "Orkid",
    "Bunga Raya",
    "Merpati",
    "Angsana",
    "Meranti",
    "Cengal",
    "Delima",
    "Permata",
    "Bayu",
]
EMAIL_DOMAINS = ["example.com", "example.net", "example.org"]

DEVICES = [
    ("Samsung", "Galaxy A55"),
    ("Samsung", "Galaxy S24"),
    ("Apple", "iPhone 15"),
    ("Apple", "iPhone 13"),
    ("Xiaomi", "Redmi Note 13"),
    ("Oppo", "A79"),
    ("Vivo", "Y36"),
    ("Honor", "X9b"),
    ("Huawei", "Nova 12"),
    ("Realme", "C67"),
]
CONTACT_REASONS = [
    "billing_query",
    "network_issue",
    "plan_change",
    "roaming",
    "sim_replacement",
    "port_out_enquiry",
    "complaint",
    "device_support",
    "payment_arrangement",
]
CONTACT_NOTES = {
    "billing_query": ["Explained charges on latest bill.", "Customer queried roaming charges on bill."],
    "network_issue": [
        "Reported weak signal at home, ticket raised with network team.",
        "Slow data in evening, advised network reset.",
    ],
    "plan_change": ["Asked about upgrading plan.", "Plan change request recorded."],
    "roaming": ["Activated roaming before travel.", "Asked for roaming pass rates."],
    "sim_replacement": ["Requested replacement SIM.", "Asked how to switch to eSIM."],
    "port_out_enquiry": ["Asked about porting procedure.", "Retention offer made, customer undecided."],
    "complaint": ["Unhappy with service quality.", "Complaint about repeated call drops."],
    "device_support": ["Help with APN settings.", "Phone not receiving MMS, settings sent."],
    "payment_arrangement": ["Requested instalment plan for overdue amount.", "Promised to pay by month end."],
}
CONSENT_TYPES = ["marketing_sms", "marketing_email", "data_sharing_partners", "third_party_disclosure"]


@dataclass
class Person:
    pid: int
    name: str
    gender: str
    dob: date
    ic: str  # as written in CRM (MyKad with dashes or passport)
    nationality: str
    state: str
    city: str
    postcode: str
    address: str
    email: str | None
    ethnicity: str


@dataclass
class Line:
    e164: str  # digits only, e.g. 60123456789
    account_no: str
    pid: int
    plan_code: str
    start: date
    end: date | None = None
    end_at: datetime | None = None
    status: str = "active"
    origin: str = "new_line"  # new_line | port_in
    legacy_id: str | None = None
    sims: list[dict] = field(default_factory=list)


@dataclass
class TelcoDataset:
    tables: dict[str, dict[str, list[dict]]]
    truth: dict[tuple[str, str], int]  # (id_type, normalized value) -> person id
    crm_person: dict[int, int]  # crm customer_id -> person id
    stories: dict[str, list[dict]]

    def counts(self) -> dict[str, int]:
        return {f"{s}.{t}": len(rows) for s, tables in self.tables.items() for t, rows in tables.items()}


def _money(x: float | Decimal) -> Decimal:
    return Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _rand_date(rng: random.Random, a: date, b: date) -> date:
    return a + timedelta(days=rng.randint(0, max((b - a).days, 0)))


def _rand_dt(rng: random.Random, a: date, b: date, hours=(8, 22)) -> datetime:
    d = _rand_date(rng, a, b)
    return datetime.combine(d, time(rng.randint(*hours), rng.randint(0, 59), rng.randint(0, 59)))


def _months(a: date, b: date) -> list[date]:
    out, d = [], date(a.year, a.month, 1)
    while d <= b:
        out.append(d)
        d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return out


def _month_end(d: date) -> date:
    nxt = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return nxt - timedelta(days=1)


class _Unique:
    def __init__(self, rng: random.Random):
        self.rng = rng
        self.seen: set[str] = set()

    def make(self, fn) -> str:
        while True:
            v = fn(self.rng)
            if v not in self.seen:
                self.seen.add(v)
                return v


def _make_name(rng: random.Random, ethnicity: str, gender: str) -> str:
    if ethnicity == "malay":
        first = rng.choice(MALAY_M if gender == "M" else MALAY_F)
        return f"{first} {'bin' if gender == 'M' else 'binti'} {rng.choice(MALAY_FATHER)}"
    if ethnicity == "chinese":
        given = rng.choice(CHINESE_M if gender == "M" else CHINESE_F)
        name = f"{rng.choice(CHINESE_SURNAME)} {given}"
        if rng.random() < 0.25:
            name = f"{rng.choice(ENGLISH_M if gender == 'M' else ENGLISH_F)} {name}"
        return name
    given = rng.choice(INDIAN_M if gender == "M" else INDIAN_F)
    return f"{given} {'a/l' if gender == 'M' else 'a/p'} {rng.choice(INDIAN_FATHER)}"


def name_variant(rng: random.Random, name: str) -> str:
    """How the same name gets typed differently on a second registration."""
    swaps = [
        ("Muhammad", "Mohd"),
        ("Mohd", "Mohamad"),
        (" binti ", " bt "),
        (" bin ", " b. "),
        (" a/l ", " s/o "),
        (" a/p ", " d/o "),
    ]
    for a, b in swaps:
        if a in name and rng.random() < 0.8:
            return name.replace(a, b, 1)
    words = name.split()
    if len(words) >= 3 and words[0] in ENGLISH_M + ENGLISH_F:
        return " ".join(words[1:]) + ", " + words[0]  # "Tan Wei Ming, Jason"
    return name.upper()


def generate(scale: float = 1.0, seed: int = 7) -> TelcoDataset:
    rng = random.Random(seed)
    n_people = max(int(5000 * scale), 60)

    ics, msisdns, accounts = _Unique(rng), _Unique(rng), _Unique(rng)
    iccids, imsis, imeis, legacy = _Unique(rng), _Unique(rng), _Unique(rng), _Unique(rng)
    port_refs = _Unique(rng)

    def new_msisdn(r: random.Random) -> str:
        prefix = r.choices(["11", "12", "13", "14", "16", "17", "18", "19"], [14, 16, 12, 8, 14, 16, 10, 10])[
            0
        ]
        n = 8 if prefix == "11" else 7
        return "60" + prefix + "".join(r.choice("0123456789") for _ in range(n))

    def new_iccid(r: random.Random) -> str:
        partial = "896099" + "".join(r.choice("0123456789") for _ in range(12))
        return partial + luhn_digit(partial)

    def new_imsi(r: random.Random) -> str:
        return "50299" + "".join(r.choice("0123456789") for _ in range(10))

    def new_imei(r: random.Random) -> str:
        partial = "35" + "".join(r.choice("0123456789") for _ in range(12))
        return partial + luhn_digit(partial)

    # ------------------------------------------------------------------ people
    people: list[Person] = []
    state_names = [s[0] for s in STATES]
    state_w = [s[1] for s in STATES]
    for pid in range(1, n_people + 1):
        roll = rng.random()
        ethnicity = (
            "malay" if roll < 0.56 else "chinese" if roll < 0.83 else "indian" if roll < 0.97 else "foreign"
        )
        gender = rng.choice("MF")
        dob = _rand_date(rng, date(1952, 1, 1), date(2006, 12, 31))
        state = rng.choices(state_names, state_w)[0]
        if ethnicity == "foreign":
            name, gender, nationality = rng.choice(FOREIGN)
            ic = ics.make(lambda r: r.choice("AHK") + "".join(r.choice("0123456789") for _ in range(8)))
        else:
            nationality = "Malaysia"
            name = _make_name(rng, ethnicity, gender)
            birth_state = state if rng.random() < 0.7 else rng.choices(state_names, state_w)[0]
            pb = rng.choice(STATE_PB_CODES[birth_state])

            def mykad(r, dob=dob, pb=pb, gender=gender):
                last = r.choice("13579" if gender == "M" else "02468")
                return f"{dob:%y%m%d}-{pb}-{r.randint(0, 999):03d}{last}"

            ic = ics.make(mykad)
        city, pc_prefix = rng.choice(next(s[2] for s in STATES if s[0] == state))
        postcode = (pc_prefix + "".join(rng.choice("0123456789") for _ in range(5)))[:5]
        street = rng.choice(STREETS)
        address = f"No. {rng.randint(1, 120)}, Jalan {street} {rng.randint(1, 12)}, Taman {rng.choice(['Sri', 'Desa', 'Seri'])} {rng.choice(STREETS)}"
        email = None
        if rng.random() < 0.85:
            handle = name.split()[0].lower().replace("/", "") + str(rng.randint(1, 9999))
            email = f"{handle}@{rng.choice(EMAIL_DOMAINS)}"
        people.append(
            Person(pid, name, gender, dob, ic, nationality, state, city, postcode, address, email, ethnicity)
        )

    # ------------------------------------------------------------------ accounts and lines
    acct_rows: list[dict] = []
    lines: list[Line] = []
    acct_owner: dict[str, int] = {}
    acct_type: dict[str, str] = {}
    for p in people:
        adult_since = date(p.dob.year + 18, p.dob.month, min(p.dob.day, 28))
        for _ in range(2 if rng.random() < 0.15 else 1):
            atype = "postpaid" if rng.random() < 0.56 else "prepaid"
            account_no = accounts.make(lambda r: "ACC" + str(r.randint(10_000_000, 99_999_999)))
            earliest = max(adult_since, date(2012, 1, 1))
            if rng.random() < 0.1 or earliest >= START:
                opened = _rand_date(rng, START, END - timedelta(days=20))  # new customer this year
            else:
                opened = _rand_date(rng, earliest, START - timedelta(days=1))
            id_no = norm_ic(p.ic)
            acct_rows.append(
                {
                    "account_no": account_no,
                    "id_no": id_no,
                    "account_name": p.name.upper(),
                    "account_type": atype,
                    "opened_on": opened,
                    "status": "active",
                    "credit_class": rng.choices("ABC", [70, 22, 8])[0] if atype == "postpaid" else "P",
                }
            )
            acct_owner[account_no] = p.pid
            acct_type[account_no] = atype
            n_lines = rng.choices([1, 2, 3, 4], [60, 25, 10, 5])[0] if atype == "postpaid" else 1
            for i in range(n_lines):
                if atype == "postpaid":
                    plan = (
                        rng.choices(["PP38", "PP58", "PP88", "PP128"], [30, 35, 25, 10])[0]
                        if i == 0
                        else "PPSUP"
                    )
                else:
                    plan = rng.choices(["PR15", "PR30", "PR45"], [35, 45, 20])[0]
                start = opened if i == 0 else _rand_date(rng, opened, END - timedelta(days=5))
                origin = "port_in" if rng.random() < 0.12 else "new_line"
                ln = Line(msisdns.make(new_msisdn), account_no, p.pid, plan, start, origin=origin)
                if start < LEGACY_CUTOVER:
                    ln.legacy_id = legacy.make(lambda r: "SUB" + str(r.randint(100_000_000, 999_999_999)))
                lines.append(ln)

    # A few billing records carry a mistyped IC (one digit off): identity matching has to fall back to
    # the mobile number for those, and fails when that is not known to CRM either.
    for row in acct_rows:
        if rng.random() < 0.006 and row["id_no"].isdigit():
            pos = rng.randint(6, 11)
            digit = str((int(row["id_no"][pos]) + rng.randint(1, 9)) % 10)
            row["id_no"] = row["id_no"][:pos] + digit + row["id_no"][pos + 1 :]

    # ------------------------------------------------------------------ line lifecycle events
    port_rows: list[dict] = []
    swap_rows: list[dict] = []
    swap_times: dict[str, list[datetime]] = {}
    contacts_extra: list[tuple[int, datetime, str, str, str]] = []  # pid, at, reason, outcome, note
    stories: dict[str, list[dict]] = {"sim_swap_port_out": [], "port_out_unpaid": [], "duplicate_crm": []}
    bad_payers: dict[str, date] = {}  # account -> first unpaid bill period

    def port_ref(at: datetime) -> str:
        return port_refs.make(lambda r: f"MNP-{at:%y%m%d}-{r.randint(0, 99999):05d}")

    def add_port(
        line: Line,
        direction: str,
        requested: datetime,
        status: str,
        reason: str | None,
        completed: datetime | None,
        other: str,
        id_no: str | None = None,
    ) -> dict:
        person = people[line.pid - 1]
        row = {
            "port_ref": port_ref(requested),
            "msisdn": msisdn_porting(line.e164),
            "direction": direction,
            "donor_operator": HOME_OPERATOR if direction == "port_out" else other,
            "recipient_operator": other if direction == "port_out" else HOME_OPERATOR,
            "subscriber_id_no": id_no or (person.ic if rng.random() < 0.5 else norm_ic(person.ic)),
            "legacy_subscriber_id": line.legacy_id if direction == "port_out" else None,
            "requested_at": requested,
            "completed_at": completed,
            "status": status,
            "rejection_reason": reason,
        }
        port_rows.append(row)
        return row

    def end_line(line: Line, when: datetime, status: str) -> None:
        line.end, line.end_at, line.status = when.date(), when, status

    by_account: dict[str, list[Line]] = {}
    for ln in lines:
        by_account.setdefault(ln.account_no, []).append(ln)

    # port-ins that happened inside the window have a porting record
    for ln in lines:
        if ln.origin == "port_in" and ln.start >= START:
            req = datetime.combine(ln.start, time(rng.randint(8, 11), rng.randint(0, 59)))
            add_port(
                ln,
                "port_in",
                req,
                "completed",
                None,
                req + timedelta(hours=rng.randint(2, 6)),
                rng.choice(OTHER_OPERATORS),
            )

    postpaid_lines = [
        ln for ln in lines if acct_type[ln.account_no] == "postpaid" and ln.start < START - timedelta(days=60)
    ]
    rng.shuffle(postpaid_lines)
    used: set[str] = set()

    # Story 1: SIM swap, then the number is ported out within 48 hours (a SIM-swap fraud pattern).
    n_fraud = max(3, int(8 * scale))
    for ln in postpaid_lines[:n_fraud]:
        used.add(ln.e164)
        swapped = _rand_dt(rng, START + timedelta(days=30), END - timedelta(days=10), hours=(9, 20))
        swap_times.setdefault(ln.e164, []).append(swapped)
        swap_rows.append(
            {
                "msisdn": ln.e164,
                "swapped_at": swapped,
                "channel": rng.choice(["call_centre", "online"]),
                "reason": "lost",
                "store_code": None,
            }
        )
        gap = timedelta(hours=rng.uniform(4, 40))
        requested = (swapped + gap).replace(microsecond=0)
        completed = (requested + timedelta(hours=rng.uniform(2, 6))).replace(microsecond=0)
        row = add_port(ln, "port_out", requested, "completed", None, completed, rng.choice(OTHER_OPERATORS))
        end_line(ln, completed, "ported_out")
        complaint_at = completed + timedelta(hours=rng.uniform(10, 50))
        contacts_extra.append(
            (
                ln.pid,
                complaint_at,
                "complaint",
                "escalated",
                "Customer reports no service and says they did not request a SIM replacement or port-out.",
            )
        )
        stories["sim_swap_port_out"].append(
            {
                "person": ln.pid,
                "ic": people[ln.pid - 1].ic,
                "msisdn": msisdn_billing(ln.e164),
                "account_no": ln.account_no,
                "swapped_at": swapped.isoformat(sep=" "),
                "port_requested_at": requested.isoformat(sep=" "),
                "hours_between": round(gap.total_seconds() / 3600, 1),
                "port_ref": row["port_ref"],
            }
        )

    # Story 2: port-out rejected because the account has an unpaid balance.
    n_unpaid = max(3, int(15 * scale))
    for ln in postpaid_lines[n_fraud : n_fraud + n_unpaid]:
        used.add(ln.e164)
        stop = _months(START, END)[rng.randint(3, 6)]
        bad_payers[ln.account_no] = stop
        requested = _rand_dt(rng, END - timedelta(days=75), END - timedelta(days=5), hours=(9, 20))
        row = add_port(
            ln, "port_out", requested, "rejected", "outstanding_balance", None, rng.choice(OTHER_OPERATORS)
        )
        contacts_extra.append(
            (
                ln.pid,
                requested + timedelta(days=rng.randint(1, 4)),
                "port_out_enquiry",
                "follow_up",
                "Port-out was rejected. Customer told to settle overdue bills before porting.",
            )
        )
        stories["port_out_unpaid"].append(
            {
                "person": ln.pid,
                "ic": people[ln.pid - 1].ic,
                "msisdn": msisdn_billing(ln.e164),
                "account_no": ln.account_no,
                "port_ref": row["port_ref"],
                "requested_at": requested.isoformat(sep=" "),
                "unpaid_since": stop.isoformat(),
            }
        )

    # Ordinary churn, swaps and rejections for everyone else.
    for ln in lines:
        if ln.e164 in used:
            continue
        lo = max(ln.start + timedelta(days=1), START)
        if lo >= END - timedelta(days=3):
            continue
        r = rng.random()
        if r < 0.035:
            requested = _rand_dt(rng, lo, END - timedelta(days=2), hours=(9, 21))
            completed = requested + timedelta(hours=rng.uniform(2, 30))
            add_port(ln, "port_out", requested, "completed", None, completed, rng.choice(OTHER_OPERATORS))
            end_line(ln, completed, "ported_out")
            continue
        if r < 0.05:
            end_line(ln, _rand_dt(rng, lo, END), "terminated")
            continue
        if r < 0.058:
            person = people[ln.pid - 1]
            wrong = norm_ic(person.ic)
            if wrong.isdigit():
                wrong = wrong[:-3] + f"{(int(wrong[-3:]) + 37) % 1000:03d}"
            requested = _rand_dt(rng, lo, END - timedelta(days=1), hours=(9, 21))
            reason = rng.choice(["id_mismatch", "active_contract"])
            add_port(
                ln,
                "port_out",
                requested,
                "rejected",
                reason,
                None,
                rng.choice(OTHER_OPERATORS),
                id_no=wrong if reason == "id_mismatch" else None,
            )
        elif r < 0.062:
            requested = _rand_dt(rng, lo, END - timedelta(days=1), hours=(9, 21))
            add_port(
                ln,
                "port_out",
                requested,
                rng.choice(["cancelled", "pending"]),
                None,
                None,
                rng.choice(OTHER_OPERATORS),
            )
        n_swaps = 1 if rng.random() < 0.05 else 0
        n_swaps += 1 if n_swaps and rng.random() < 0.15 else 0
        for _ in range(n_swaps):
            at = _rand_dt(rng, lo, END - timedelta(days=1), hours=(10, 21))
            reason = rng.choices(["lost", "damaged", "upgrade_esim", "stolen"], [35, 30, 25, 10])[0]
            channel = rng.choices(["store", "online", "call_centre"], [60, 25, 15])[0]
            swap_times.setdefault(ln.e164, []).append(at)
            swap_rows.append(
                {
                    "msisdn": ln.e164,
                    "swapped_at": at,
                    "channel": channel,
                    "reason": reason,
                    "store_code": f"ST{rng.randint(100, 180)}" if channel == "store" else None,
                }
            )

    # a few more accounts simply stop paying
    for acc in acct_owner:
        if acct_type[acc] == "postpaid" and acc not in bad_payers and rng.random() < 0.03:
            bad_payers[acc] = _months(START, END)[rng.randint(2, 10)]

    # ------------------------------------------------------------------ network: sims, swaps, devices, activations
    sim_rows: list[dict] = []
    act_rows: list[dict] = []
    dev_rows: list[dict] = []
    swap_rows.sort(key=lambda s: s["swapped_at"])
    for ln in lines:
        start_dt = datetime.combine(ln.start, time(rng.randint(9, 20), rng.randint(0, 59)))
        end_dt = ln.end_at
        current = {
            "iccid": iccids.make(new_iccid),
            "imsi": imsis.make(new_imsi),
            "msisdn": ln.e164,
            "sim_type": "esim" if rng.random() < 0.08 else "physical",
            "status": "active",
            "activated_at": start_dt,
            "deactivated_at": None,
        }
        sims = [current]
        act_rows.append(
            {
                "msisdn": ln.e164,
                "iccid": current["iccid"],
                "activated_at": start_dt,
                "activation_type": ln.origin,
                "dealer_code": f"DLR{rng.randint(1000, 1400)}",
            }
        )
        for at in sorted(swap_times.get(ln.e164, [])):
            if at <= start_dt or (end_dt and at >= end_dt):
                continue
            swap = next(s for s in swap_rows if s["msisdn"] == ln.e164 and s["swapped_at"] == at)
            new = {
                "iccid": iccids.make(new_iccid),
                "imsi": imsis.make(new_imsi),
                "msisdn": ln.e164,
                "sim_type": "esim" if swap["reason"] == "upgrade_esim" else "physical",
                "status": "active",
                "activated_at": at,
                "deactivated_at": None,
            }
            current["status"], current["deactivated_at"] = "replaced", at
            swap["old_iccid"], swap["new_iccid"] = current["iccid"], new["iccid"]
            act_rows.append(
                {
                    "msisdn": ln.e164,
                    "iccid": new["iccid"],
                    "activated_at": at + timedelta(minutes=rng.randint(2, 40)),
                    "activation_type": "sim_swap",
                    "dealer_code": swap["store_code"] or "ONLINE",
                }
            )
            sims.append(new)
            current = new
        if end_dt:
            current["status"], current["deactivated_at"] = "deactivated", end_dt
        ln.sims = sims
        sim_rows.extend(sims)

        seen_from = max(start_dt, datetime.combine(START, time(0)))
        seen_to = end_dt or datetime.combine(END, time(23, 0))
        if seen_from < seen_to:
            brand, model = rng.choice(DEVICES)
            switch = (
                seen_from + (seen_to - seen_from) * rng.uniform(0.3, 0.8) if rng.random() < 0.25 else None
            )
            dev_rows.append(
                {
                    "imei": imeis.make(new_imei),
                    "msisdn": ln.e164,
                    "brand": brand,
                    "model": model,
                    "first_seen": seen_from,
                    "last_seen": switch or seen_to,
                }
            )
            if switch:
                brand, model = rng.choice(DEVICES)
                dev_rows.append(
                    {
                        "imei": imeis.make(new_imei),
                        "msisdn": ln.e164,
                        "brand": brand,
                        "model": model,
                        "first_seen": switch,
                        "last_seen": seen_to,
                    }
                )
    swap_rows = [s for s in swap_rows if "old_iccid" in s]
    for i, s in enumerate(swap_rows, 1):
        s["swap_id"] = i
    for i, a in enumerate(sorted(act_rows, key=lambda a: a["activated_at"]), 1):
        a["activation_id"] = i
    act_rows.sort(key=lambda a: a["activation_id"])
    dev_rows.sort(key=lambda d: d["first_seen"])
    for i, d in enumerate(dev_rows, 1):
        d["device_id"] = i

    # ------------------------------------------------------------------ billing: subscriptions, invoices, payments
    sub_rows = []
    for i, ln in enumerate(sorted(lines, key=lambda ln: ln.start), 1):
        sub_rows.append(
            {
                "subscription_id": i,
                "account_no": ln.account_no,
                "service_no": msisdn_billing(ln.e164),
                "plan_code": ln.plan_code,
                "start_date": ln.start,
                "end_date": ln.end,
                "status": ln.status,
            }
        )

    inv_rows: list[dict] = []
    pay_rows: list[dict] = []
    periods = _months(date(2025, 11, 1), date(2026, 10, 1))
    for row in acct_rows:
        acc = row["account_no"]
        acc_lines = by_account[acc]
        if all(ln.end for ln in acc_lines):
            row["status"] = "closed"
        if acct_type[acc] == "prepaid":
            for m in _months(START, END):
                live = [
                    ln for ln in acc_lines if ln.start <= _month_end(m) and (ln.end is None or ln.end >= m)
                ]
                if not live:
                    continue
                for _ in range(rng.choices([0, 1, 2, 3], [15, 45, 30, 10])[0]):
                    lo, hi = max(m, live[0].start), min(_month_end(m), live[0].end or END)
                    if lo > hi:
                        continue
                    pay_rows.append(
                        {
                            "account_no": acc,
                            "invoice_no": None,
                            "paid_at": _rand_dt(rng, lo, hi),
                            "amount": _money(rng.choice([10, 15, 30, 30, 50, 100])),
                            "method": rng.choice(["ewallet", "card", "reload_pin", "fpx"]),
                            "payment_type": "prepaid_reload",
                        }
                    )
            continue
        late_payer = rng.random() < 0.12
        for period in periods:
            pend = _month_end(period)
            live = [ln for ln in acc_lines if ln.start <= pend and (ln.end is None or ln.end >= period)]
            if not live:
                continue
            base = sum(PLAN_FEE[ln.plan_code] for ln in live)
            if rng.random() < 0.15:
                base += _money(rng.uniform(5, 80))  # roaming, IDD, extra data
            amount = _money(base * Decimal("1.08"))  # 8% service tax
            issue = pend + timedelta(days=1)
            due = issue + timedelta(days=21)
            inv_no = f"INV{issue:%y%m}{len(inv_rows) + 1:07d}"
            paid = Decimal("0.00")
            stop = bad_payers.get(acc)
            if stop is None or period < stop:
                if late_payer and rng.random() < 0.5:
                    pay_day = due + timedelta(days=rng.randint(3, 35))
                else:
                    pay_day = issue + timedelta(days=rng.randint(1, 20))
                if pay_day <= END:
                    method = rng.choices(
                        ["auto_debit", "fpx", "card", "ewallet", "cash"], [30, 30, 20, 15, 5]
                    )[0]
                    partial = rng.random() < 0.03
                    paid = _money(amount / 2) if partial else amount
                    pay_rows.append(
                        {
                            "account_no": acc,
                            "invoice_no": inv_no,
                            "paid_at": datetime.combine(
                                pay_day, time(rng.randint(7, 23), rng.randint(0, 59))
                            ),
                            "amount": paid,
                            "method": method,
                            "payment_type": "bill_payment",
                        }
                    )
            status = "paid" if paid == amount else "partially_paid" if paid > 0 else "unpaid"
            inv_rows.append(
                {
                    "invoice_no": inv_no,
                    "account_no": acc,
                    "bill_period": period,
                    "issue_date": issue,
                    "due_date": due,
                    "amount_due": amount,
                    "amount_paid": paid,
                    "status": status,
                }
            )
        if acc in bad_payers and row["status"] == "active" and rng.random() < 0.4:
            row["status"] = "suspended"
    pay_rows.sort(key=lambda p: p["paid_at"])
    for i, p in enumerate(pay_rows, 1):
        p["payment_id"] = i
    for story in stories["port_out_unpaid"]:
        unpaid = [i for i in inv_rows if i["account_no"] == story["account_no"] and i["status"] != "paid"]
        story["unpaid_invoices"] = len(unpaid)
        story["outstanding"] = str(sum(i["amount_due"] - i["amount_paid"] for i in unpaid))

    # ------------------------------------------------------------------ CRM: customers (with duplicates), contacts, consents
    first_line: dict[int, Line] = {}
    for ln in sorted(lines, key=lambda ln: ln.start):
        first_line.setdefault(ln.pid, ln)
    person_since: dict[int, date] = {}
    for r in acct_rows:
        pid = acct_owner[r["account_no"]]
        person_since[pid] = min(person_since.get(pid, r["opened_on"]), r["opened_on"])
    lines_of: dict[int, list[Line]] = {}
    for ln in lines:
        lines_of.setdefault(ln.pid, []).append(ln)
    cust_rows: list[dict] = []
    crm_person: dict[int, int] = {}
    order = sorted(people, key=lambda p: (person_since[p.pid], p.pid))
    for p in order:
        cid = 100_001 + len(cust_rows)
        live = [ln for ln in lines_of[p.pid] if ln.end is None]
        cust_rows.append(
            {
                "customer_id": cid,
                "full_name": p.name,
                "ic_number": p.ic,
                "date_of_birth": p.dob,
                "gender": p.gender,
                "nationality": p.nationality,
                "email": p.email,
                "mobile_no": msisdn_crm(first_line[p.pid].e164),
                "address_line": p.address,
                "city": p.city,
                "state": p.state,
                "postcode": p.postcode,
                "customer_since": person_since[p.pid],
                "status": "active" if live else "inactive",
            }
        )
        crm_person[cid] = p.pid

    # Story 3: the same person registered twice (name typed differently, IC with or without dashes).
    n_dupes = max(3, int(110 * scale))
    dup_people = rng.sample(people, n_dupes)
    for p in dup_people:
        original = next(c for c in cust_rows if crm_person[c["customer_id"]] == p.pid)
        cid = 100_001 + len(cust_rows)
        ic = p.ic if rng.random() < 0.5 else norm_ic(p.ic)
        other_city_state = rng.choices(state_names, state_w)[0]
        city, pcp = rng.choice(next(s[2] for s in STATES if s[0] == other_city_state))
        own_lines = lines_of[p.pid]
        dup = dict(original)
        dup.update(
            {
                "customer_id": cid,
                "full_name": name_variant(rng, p.name),
                "ic_number": ic,
                "email": None if rng.random() < 0.5 else original["email"],
                "mobile_no": msisdn_crm(rng.choice(own_lines).e164),
                "address_line": f"No. {rng.randint(1, 90)}, Jalan {rng.choice(STREETS)} {rng.randint(1, 9)}",
                "city": city,
                "state": other_city_state,
                "postcode": (pcp + "00000")[:5],
                "customer_since": _rand_date(rng, original["customer_since"], END),
            }
        )
        cust_rows.append(dup)
        crm_person[cid] = p.pid
        stories["duplicate_crm"].append(
            {
                "person": p.pid,
                "ic": p.ic,
                "customer_ids": [original["customer_id"], cid],
                "names": [original["full_name"], dup["full_name"]],
            }
        )
    # one duplicate whose IC was mistyped: identity matching cannot merge it (a known miss)
    typo = cust_rows[-1]
    if typo["ic_number"][:1].isdigit():
        d = norm_ic(typo["ic_number"])
        typo["ic_number"] = d[:8] + f"{(int(d[8:11]) + 211) % 1000:03d}" + d[11]
        stories["duplicate_crm"][-1]["ic_typo"] = True

    pid_to_cids: dict[int, list[int]] = {}
    for cid, pid in crm_person.items():
        pid_to_cids.setdefault(pid, []).append(cid)

    contact_rows: list[dict] = []
    agents = [f"AG{n:04d}" for n in rng.sample(range(1000, 9999), 60)]
    for c in cust_rows:
        for _ in range(rng.choices([0, 1, 2, 3, 4, 6], [30, 25, 20, 13, 8, 4])[0]):
            reason = rng.choice(CONTACT_REASONS)
            lo = max(c["customer_since"], START)
            if lo > END:
                continue
            contact_rows.append(
                {
                    "customer_id": c["customer_id"],
                    "contact_at": _rand_dt(rng, lo, END),
                    "channel": rng.choices(
                        ["call_centre", "store", "app_chat", "email", "whatsapp"], [40, 20, 20, 10, 10]
                    )[0],
                    "reason": reason,
                    "outcome": rng.choices(
                        ["resolved", "follow_up", "escalated", "no_action"], [60, 20, 10, 10]
                    )[0],
                    "agent_id": rng.choice(agents),
                    "notes": rng.choice(CONTACT_NOTES[reason]),
                }
            )
    for pid, at, reason, outcome, note in contacts_extra:
        contact_rows.append(
            {
                "customer_id": min(pid_to_cids[pid]),
                "contact_at": at.replace(microsecond=0),
                "channel": "call_centre",
                "reason": reason,
                "outcome": outcome,
                "agent_id": rng.choice(agents),
                "notes": note,
            }
        )
    contact_rows.sort(key=lambda r: r["contact_at"])
    for i, r in enumerate(contact_rows, 1):
        r["contact_id"] = i

    consent_rows: list[dict] = []
    for c in cust_rows:
        for ctype in CONSENT_TYPES:
            granted = (
                rng.random()
                < {
                    "marketing_sms": 0.45,
                    "marketing_email": 0.4,
                    "data_sharing_partners": 0.2,
                    "third_party_disclosure": 0.1,
                }[ctype]
            )
            consent_rows.append(
                {
                    "consent_id": len(consent_rows) + 1,
                    "customer_id": c["customer_id"],
                    "consent_type": ctype,
                    "granted": granted,
                    "recorded_at": datetime.combine(
                        c["customer_since"], time(rng.randint(9, 20), rng.randint(0, 59))
                    ),
                }
            )

    # ------------------------------------------------------------------ porting ids, sort order
    port_rows.sort(key=lambda r: r["requested_at"])
    for r in port_rows:
        r["requested_at"] = r["requested_at"].replace(microsecond=0)
        if r["completed_at"]:
            r["completed_at"] = r["completed_at"].replace(microsecond=0)
    for s in swap_rows:
        s["swapped_at"] = s["swapped_at"].replace(microsecond=0)
    for s in sim_rows:
        for k in ("activated_at", "deactivated_at"):
            if s[k]:
                s[k] = s[k].replace(microsecond=0)
    for d in dev_rows:
        d["first_seen"] = d["first_seen"].replace(microsecond=0)
        d["last_seen"] = d["last_seen"].replace(microsecond=0)
    for a in act_rows:
        a["activated_at"] = a["activated_at"].replace(microsecond=0)

    # ------------------------------------------------------------------ network rows in the network's own format
    for s in sim_rows:
        s["msisdn"] = msisdn_network(s["msisdn"])
    for d in dev_rows:
        d["msisdn"] = msisdn_network(d["msisdn"])

    # ------------------------------------------------------------------ ground truth
    truth: dict[tuple[str, str], int] = {}
    for cid, pid in crm_person.items():
        truth[("crm_customer_id", str(cid))] = pid
    for p in people:
        truth[("ic", norm_ic(p.ic))] = p.pid
    for c in cust_rows:  # includes the IC as typed on a duplicate record, typo or not
        truth.setdefault(("ic", norm_ic(c["ic_number"])), crm_person[c["customer_id"]])
    for row in acct_rows:  # and as typed in billing
        truth.setdefault(("ic", row["id_no"]), acct_owner[row["account_no"]])
    for acc, pid in acct_owner.items():
        truth[("account", acc)] = pid
    msisdn_owner = {}
    for ln in lines:
        truth[("msisdn", "+" + ln.e164)] = ln.pid
        msisdn_owner[ln.e164] = ln.pid
        if ln.legacy_id and any(r["legacy_subscriber_id"] == ln.legacy_id for r in port_rows):
            truth[("legacy_id", ln.legacy_id)] = ln.pid
        for s in ln.sims:
            truth[("iccid", s["iccid"])] = ln.pid
            truth[("imsi", s["imsi"])] = ln.pid
    for d in dev_rows:
        truth[("imei", d["imei"])] = msisdn_owner[d["msisdn"]]
    for r in port_rows:
        truth[("port_ref", r["port_ref"])] = msisdn_owner[
            r["msisdn"].replace("+", "").replace(" ", "").replace("-", "")
        ]

    tables = {
        "crm": {"customers": cust_rows, "contact_history": contact_rows, "consents": consent_rows},
        "billing": {
            "plans": [
                {"plan_code": c, "plan_name": n, "plan_type": t, "monthly_fee": Decimal(f), "data_gb": g}
                for c, n, t, f, g in PLANS
            ],
            "accounts": acct_rows,
            "subscriptions": sub_rows,
            "invoices": inv_rows,
            "payments": pay_rows,
        },
        "network": {"sims": sim_rows, "sim_swaps": swap_rows, "devices": dev_rows, "activations": act_rows},
        "porting": {
            "operators": [{"operator_code": c, "operator_name": n} for c, n in OPERATORS],
            "port_requests": port_rows,
        },
    }
    return TelcoDataset(tables=tables, truth=truth, crm_person=crm_person, stories=stories)
