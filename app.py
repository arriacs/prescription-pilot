from __future__ import annotations

from datetime import datetime, time, timedelta
from html import escape
from io import BytesIO
from pathlib import Path
import re
import sqlite3
import json

import pandas as pd
import streamlit as st


st.set_page_config(
    page_title="Prescription Pilot | Medication Profile",
    page_icon="💊",
    layout="wide",
)


PROFILE_COLUMNS = ["Medication Type", "Dosage", "Route", "Frequency", "image"]
USER_PROFILE_COLUMNS = ["preferredmorning", "preferredmidday", "preferrednight"]
FDA_PRODUCTS_FILE = Path(__file__).parent / "FDA" / "Products.csv"
DATABASE_FILE = Path(__file__).parent / "prescription_pilot.db"
REMINDER_TIME_BLOCKS = ["Early morning", "Morning", "Mid-day", "Afternoon", "Evening", "Night"]
REMINDER_LABELS = [f"Reminder {number}" for number in range(1, 7)]
DEFAULT_REMINDER_TIMES = {
    "Early morning": time(6, 0),
    "Morning": time(8, 0),
    "Mid-day": time(12, 0),
    "Afternoon": time(15, 0),
    "Evening": time(18, 0),
    "Night": time(20, 0),
}


def time_to_text(value: time) -> str:
    return value.strftime("%H:%M")


def text_to_time(value: str | None, fallback: time) -> time:
    if not value:
        return fallback
    try:
        return datetime.strptime(value, "%H:%M").time()
    except ValueError:
        return fallback


def saved_times_to_list(value: str | None) -> list[time]:
    """Read new JSON reminder storage or an older single-time value."""
    try:
        values = json.loads(value or "")
        if isinstance(values, list):
            parsed = [text_to_time(str(item), time(8, 0)) for item in values]
            return parsed or [time(8, 0)]
    except (TypeError, json.JSONDecodeError):
        pass
    return [text_to_time(value, time(8, 0))]


def saved_slots_to_list(value: str | None, count: int) -> list[str]:
    try:
        values = json.loads(value or "")
        if isinstance(values, list):
            return [str(item) for item in values][:count]
    except (TypeError, json.JSONDecodeError):
        pass
    return [str(value or "Reminder 1")]


def times_to_storage(values: list[time]) -> str:
    return json.dumps([time_to_text(value) for value in values])


def slots_to_storage(values: list[str]) -> str:
    return json.dumps(values)


def create_database() -> None:
    with sqlite3.connect(DATABASE_FILE) as connection:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS MedicationProfile (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                medication_name TEXT NOT NULL,
                medication_type TEXT NOT NULL,
                dosage TEXT NOT NULL,
                route TEXT NOT NULL,
                frequency TEXT NOT NULL,
                image_name TEXT NOT NULL,
                image_bytes BLOB NOT NULL,
                reminder_time TEXT NOT NULL,
                time_slot TEXT,
                healthcare_provider_approved INTEGER NOT NULL DEFAULT 0
            )"""
        )
        medication_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(MedicationProfile)").fetchall()
        }
        if "healthcare_provider_approved" not in medication_columns:
            connection.execute(
                "ALTER TABLE MedicationProfile ADD COLUMN healthcare_provider_approved INTEGER NOT NULL DEFAULT 0"
            )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS UserProfile (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                preferredmorning TEXT NOT NULL,
                preferredmidday TEXT NOT NULL,
                preferrednight TEXT NOT NULL
            )"""
        )
        connection.execute(
            """INSERT OR IGNORE INTO UserProfile
               (id, preferredmorning, preferredmidday, preferrednight)
               VALUES (1, '08:00', '12:00', '20:00')"""
        )


def load_saved_state() -> tuple[pd.DataFrame, list[str], dict, dict, dict, dict, pd.DataFrame]:
    create_database()
    profile_rows = []
    names = []
    images = {}
    reminder_times = {}
    time_slots = {}
    provider_approvals = {}

    with sqlite3.connect(DATABASE_FILE) as connection:
        medication_rows = connection.execute(
            """SELECT medication_name, medication_type, dosage, route, frequency,
                      image_name, image_bytes, reminder_time, time_slot, healthcare_provider_approved
               FROM MedicationProfile ORDER BY id"""
        ).fetchall()
        user_row = connection.execute(
            "SELECT preferredmorning, preferredmidday, preferrednight FROM UserProfile WHERE id = 1"
        ).fetchone()

    for row in medication_rows:
        name, medication_type, dosage, route, frequency, image_name, image_bytes, reminder_text, slot, approved = row
        names.append(name)
        profile_rows.append({
            "Medication Type": medication_type,
            "Dosage": dosage,
            "Route": route,
            "Frequency": frequency,
            "image": image_name,
        })
        images[name] = {"name": image_name, "bytes": image_bytes}
        reminder_times[name] = saved_times_to_list(reminder_text)
        time_slots[name] = saved_slots_to_list(slot, len(reminder_times[name]))
        provider_approvals[name] = bool(approved)

    profile = pd.DataFrame(profile_rows, columns=PROFILE_COLUMNS)
    user_profile = pd.DataFrame(
        [{
            "preferredmorning": text_to_time(user_row[0], time(8, 0)),
            "preferredmidday": text_to_time(user_row[1], time(12, 0)),
            "preferrednight": text_to_time(user_row[2], time(20, 0)),
        }],
        columns=USER_PROFILE_COLUMNS,
    )
    return profile, names, images, reminder_times, time_slots, provider_approvals, user_profile


def initialize_state() -> None:
    """Create the in-session MedicationProfile table and image store."""
    if "state_loaded_from_database" not in st.session_state:
        (
            st.session_state.medication_profile,
            st.session_state.medication_names,
            st.session_state.medication_images,
            st.session_state.medication_reminder_times,
            st.session_state.medication_time_slots,
            st.session_state.healthcare_provider_approved,
            st.session_state.user_profile,
        ) = load_saved_state()
        st.session_state.state_loaded_from_database = True
    if "reminder_actions" not in st.session_state:
        st.session_state.reminder_actions = {
            name: {
                index: {"status": "active", "until": None}
                for index in range(len(st.session_state.medication_reminder_times.get(name, [time(8, 0)])))
            }
            for name in st.session_state.medication_names
        }
    for name in st.session_state.medication_names:
        action_state = st.session_state.reminder_actions.get(name, {})
        if "status" in action_state:
            st.session_state.reminder_actions[name] = {0: action_state}
    if "snooze_open" not in st.session_state:
        st.session_state.snooze_open = {}


@st.cache_data(show_spinner=False)
def load_fda_products() -> pd.DataFrame:
    """Load the converted FDA Products CSV when it is available."""
    if not FDA_PRODUCTS_FILE.exists():
        return pd.DataFrame()

    return pd.read_csv(
        FDA_PRODUCTS_FILE,
        dtype=str,
        low_memory=False,
        encoding="utf-8-sig",
    ).fillna("")


def normalized_columns(products: pd.DataFrame) -> dict[str, str]:
    return {
        str(column).strip().casefold().replace(" ", "").replace("_", ""): column
        for column in products.columns
    }


def find_product_matches(medication_name: str, products: pd.DataFrame) -> tuple[pd.DataFrame, str]:
    """Return FDA rows matching DrugName or ActiveIngredient."""
    if products.empty:
        return pd.DataFrame(), ""

    query = medication_name.strip().casefold()
    columns = normalized_columns(products)
    preferred_fields = [columns.get("drugname"), columns.get("activeingredient")]
    search_fields = [field for field in preferred_fields if field is not None]
    if not search_fields:
        search_fields = list(products.columns)

    for field in search_fields:
        values = products[field].astype(str)
        matches = values.str.casefold().str.contains(query, regex=False, na=False)
        if matches.any():
            return products.loc[matches], str(field)

    return pd.DataFrame(), ""


def fda_match(medication_name: str, products: pd.DataFrame) -> dict[str, str | bool]:
    """Check a medication name against FDA product and ingredient fields."""
    if products.empty:
        return {
            "status": "FDA file not loaded",
            "matched_field": "",
            "matched_value": "",
        }

    matches, field = find_product_matches(medication_name, products)
    if not matches.empty:
        return {
            "status": "Found in FDA Products",
            "matched_field": field,
            "matched_value": str(matches.iloc[0][field]),
        }

    return {
        "status": "Not found in FDA Products",
        "matched_field": "",
        "matched_value": "",
    }


def parse_strength(value: str) -> tuple[float, str] | None:
    """Parse the first numeric strength and unit, such as 10 mg or 5 mL."""
    pattern = r"(?P<number>\d+(?:\.\d+)?)\s*(?P<unit>mcg|μg|ug|mg|kg|g|ml|mL|l|L|%)(?![A-Za-z])"
    match = re.search(pattern, str(value), flags=re.IGNORECASE)
    if not match:
        return None

    unit = match.group("unit").casefold().replace("μg", "mcg")
    value_number = float(match.group("number"))
    conversions = {
        "mcg": ("mg", 0.001), "mg": ("mg", 1), "g": ("mg", 1000),
        "kg": ("mg", 1_000_000), "ml": ("ml", 1), "l": ("ml", 1000),
        "%": ("%", 1),
    }
    canonical_unit, multiplier = conversions[unit]
    return value_number * multiplier, canonical_unit


def dosage_match(medication_name: str, user_dosage: str, products: pd.DataFrame) -> dict[str, str]:
    """Compare the user's entered strength with matched FDA product strength."""
    if products.empty:
        return {"status": "FDA file not loaded", "fda_strength": "", "detail": ""}

    matches, _ = find_product_matches(medication_name, products)
    if matches.empty:
        return {"status": "Medication not found", "fda_strength": "", "detail": ""}

    columns = normalized_columns(products)
    strength_column = columns.get("strength")
    user_strength = parse_strength(user_dosage)
    if strength_column is None or user_strength is None:
        return {
            "status": "Manual review needed",
            "fda_strength": "",
            "detail": "The dosage format or FDA Strength field could not be compared.",
        }

    acceptable_strengths: list[str] = []
    lower_strengths: list[str] = []

    for _, row in matches.iterrows():
        fda_strength_text = str(row[strength_column])
        fda_strength = parse_strength(fda_strength_text)
        if fda_strength is None or fda_strength[1] != user_strength[1]:
            continue

        if user_strength[0] <= fda_strength[0]:
            acceptable_strengths.append(fda_strength_text)
        else:
            lower_strengths.append(fda_strength_text)

    if acceptable_strengths:
        return {
            "status": "Same or less than FDA strength",
            "fda_strength": ", ".join(acceptable_strengths[:5]),
            "detail": "A matching FDA product has the same or a higher strength than the user's input.",
        }

    if lower_strengths:
        return {
            "status": "Not within FDA recommended strength",
            "fda_strength": ", ".join(lower_strengths[:5]),
            "detail": "No matching FDA product has a strength as high as the user's input.",
        }

    return {
        "status": "Manual review needed",
        "fda_strength": "",
        "detail": "No compatible FDA strength unit was found for comparison.",
    }


def add_medication(
    name: str,
    medication_type: str,
    dosage: str,
    route: str,
    frequency: str,
    reminder_times: list[time],
    image_name: str,
    image_bytes: bytes,
    time_slots: list[str],
) -> None:
    """Append one completed medication row to MedicationProfile."""
    new_row = pd.DataFrame(
        [
            {
                "Medication Type": medication_type,
                "Dosage": dosage,
                "Route": route,
                "Frequency": frequency,
                "image": image_name,
            }
        ],
        columns=PROFILE_COLUMNS,
    )
    st.session_state.medication_profile = pd.concat(
        [st.session_state.medication_profile, new_row], ignore_index=True
    )
    st.session_state.medication_names.append(name)
    st.session_state.medication_images[name] = {
        "name": image_name,
        "bytes": image_bytes,
    }
    st.session_state.medication_reminder_times[name] = reminder_times
    st.session_state.reminder_actions[name] = {
        index: {"status": "active", "until": None}
        for index in range(len(reminder_times))
    }
    st.session_state.medication_time_slots[name] = time_slots
    st.session_state.healthcare_provider_approved[name] = False
    with sqlite3.connect(DATABASE_FILE) as connection:
        connection.execute(
            """INSERT INTO MedicationProfile
               (medication_name, medication_type, dosage, route, frequency,
                image_name, image_bytes, reminder_time, time_slot)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (name, medication_type, dosage, route, frequency, image_name,
             image_bytes, times_to_storage(reminder_times), slots_to_storage(time_slots)),
        )


def remove_medication(name: str, index: int) -> None:
    """Remove a medication from the database and the current session."""
    with sqlite3.connect(DATABASE_FILE) as connection:
        connection.execute(
            "DELETE FROM MedicationProfile WHERE id = (SELECT id FROM MedicationProfile ORDER BY id LIMIT 1 OFFSET ?)",
            (index,),
        )

    st.session_state.medication_profile = st.session_state.medication_profile.drop(index).reset_index(drop=True)
    st.session_state.medication_names.pop(index)
    st.session_state.medication_images.pop(name, None)
    st.session_state.medication_reminder_times.pop(name, None)
    st.session_state.medication_time_slots.pop(name, None)
    st.session_state.reminder_actions.pop(name, None)
    st.session_state.snooze_open.pop(name, None)
    st.session_state.healthcare_provider_approved.pop(name, None)


def approve_medication(name: str, index: int) -> None:
    """Record healthcare-provider approval for a red-flagged medication."""
    with sqlite3.connect(DATABASE_FILE) as connection:
        connection.execute(
            """UPDATE MedicationProfile
               SET healthcare_provider_approved = 1
               WHERE id = (SELECT id FROM MedicationProfile ORDER BY id LIMIT 1 OFFSET ?)""",
            (index,),
        )
    st.session_state.healthcare_provider_approved[name] = True


def update_medication(
    index: int,
    old_name: str,
    name: str,
    medication_type: str,
    dosage: str,
    route: str,
    frequency: str,
    reminder_times: list[time],
    time_slots: list[str],
    image_name: str | None = None,
    image_bytes: bytes | None = None,
) -> None:
    """Update one MedicationProfile row in SQLite and in session state."""
    with sqlite3.connect(DATABASE_FILE) as connection:
        if image_name is None or image_bytes is None:
            connection.execute(
                """UPDATE MedicationProfile
                   SET medication_name = ?, medication_type = ?, dosage = ?, route = ?,
                       frequency = ?, reminder_time = ?, time_slot = ?, healthcare_provider_approved = 0
                   WHERE id = (SELECT id FROM MedicationProfile ORDER BY id LIMIT 1 OFFSET ?)""",
                (name, medication_type, dosage, route, frequency,
                 times_to_storage(reminder_times), slots_to_storage(time_slots), index),
            )
        else:
            connection.execute(
                """UPDATE MedicationProfile
                   SET medication_name = ?, medication_type = ?, dosage = ?, route = ?,
                       frequency = ?, image_name = ?, image_bytes = ?, reminder_time = ?, time_slot = ?, healthcare_provider_approved = 0
                   WHERE id = (SELECT id FROM MedicationProfile ORDER BY id LIMIT 1 OFFSET ?)""",
                (name, medication_type, dosage, route, frequency, image_name, image_bytes,
                 times_to_storage(reminder_times), slots_to_storage(time_slots), index),
            )

    st.session_state.medication_profile.loc[index] = [medication_type, dosage, route, frequency, image_name or st.session_state.medication_profile.loc[index, "image"]]
    st.session_state.medication_names[index] = name
    if old_name != name:
        for mapping in (
            st.session_state.medication_images,
            st.session_state.medication_reminder_times,
            st.session_state.medication_time_slots,
            st.session_state.reminder_actions,
            st.session_state.snooze_open,
        ):
            if old_name in mapping:
                mapping[name] = mapping.pop(old_name)
    if image_name is not None and image_bytes is not None:
        st.session_state.medication_images[name] = {"name": image_name, "bytes": image_bytes}
    st.session_state.medication_reminder_times[name] = reminder_times
    st.session_state.medication_time_slots[name] = time_slots
    st.session_state.reminder_actions[name] = {
        index: {"status": "active", "until": None}
        for index in range(len(reminder_times))
    }
    st.session_state.healthcare_provider_approved[name] = False


def save_user_profile_times(morning: time, midday: time, night: time) -> None:
    st.session_state.user_profile.loc[0, "preferredmorning"] = morning
    st.session_state.user_profile.loc[0, "preferredmidday"] = midday
    st.session_state.user_profile.loc[0, "preferrednight"] = night
    with sqlite3.connect(DATABASE_FILE) as connection:
        connection.execute(
            """UPDATE UserProfile SET preferredmorning = ?, preferredmidday = ?, preferrednight = ?
               WHERE id = 1""",
            (time_to_text(morning), time_to_text(midday), time_to_text(night)),
        )


def is_once_daily(frequency: str) -> bool:
    normalized = re.sub(r"[\s_-]+", " ", frequency.strip().casefold())
    return normalized in {
        "once a day", "once daily", "one time a day", "1 time a day", "daily", "every day"
    }


def preferred_profile_time(slot: str) -> time:
    column_by_slot = {
        "Morning": "preferredmorning",
        "Mid-day": "preferredmidday",
        "Night": "preferrednight",
    }
    return st.session_state.user_profile.iloc[0][column_by_slot[slot]]


def default_reminder_time(slot: str) -> time:
    """Return the UserProfile time when available, otherwise the block default."""
    if slot in {"Morning", "Mid-day", "Night"}:
        return preferred_profile_time(slot)
    return DEFAULT_REMINDER_TIMES[slot]


def parse_reminder_time(value: str) -> time | None:
    """Parse common time entries and return a time object."""
    for time_format in ("%H:%M", "%I:%M %p", "%I:%M%p", "%H%M", "%I%M %p", "%I%M%p"):
        try:
            return datetime.strptime(value.strip().upper(), time_format).time()
        except ValueError:
            continue
    return None


def normalize_reminder_widget(widget_key: str) -> None:
    """Rewrite a reminder field as HH:MM when the user finishes entering it."""
    raw_value = st.session_state.get(widget_key, "").strip()
    parsed_time = parse_reminder_time(raw_value)
    if parsed_time is not None:
        st.session_state[widget_key] = parsed_time.strftime("%H:%M")


def render_reminder_blocks(
    key_prefix: str,
    current_slot: str | list[str] | None = None,
    current_time: time | list[time] | None = None,
) -> tuple[list[str], list[time], str | None]:
    """Render six horizontal reminder fields and require one to six times."""
    columns = st.columns(6, gap="small")
    current_slots = current_slot if isinstance(current_slot, list) else ([current_slot] if current_slot else [])
    current_times = current_time if isinstance(current_time, list) else ([current_time] if current_time else [])
    entered_values = []
    for number, column in enumerate(columns):
        label = REMINDER_LABELS[number]
        widget_key = f"{key_prefix}_{number}"
        with column:
            default_value = ""
            if label in current_slots:
                time_index = current_slots.index(label)
                if time_index < len(current_times):
                    default_value = current_times[time_index].strftime("%H:%M")
            value = st.text_input(
                label,
                value=default_value,
                placeholder="HH:MM",
                key=widget_key,
            ).strip()
            if value:
                entered_values.append((label, value))

    if not entered_values:
        return [], [], "Enter at least one reminder time."
    parsed_slots = []
    parsed_times = []
    for label, value in entered_values:
        parsed_time = parse_reminder_time(value)
        if parsed_time is None:
            return [], [], f"Enter a valid time for {label}, such as 08:00 or 8:00 AM."
        parsed_slots.append(label)
        parsed_times.append(parsed_time)
    st.caption("Saved reminder times: " + ", ".join(parsed_time.strftime("%H:%M") for parsed_time in parsed_times))
    return parsed_slots, parsed_times, None


def medication_reminder_times(name: str) -> list[time]:
    value = st.session_state.medication_reminder_times.get(name, [time(8, 0)])
    return value if isinstance(value, list) else [value]


def medication_reminder_time(name: str) -> time:
    return medication_reminder_times(name)[0]


initialize_state()

st.markdown(
    """
    <style>
    :root {
        --cream: #f7f0e6;
        --paper: #fffdf8;
        --brown: #3e2b25;
        --muted-brown: #78675d;
        --orange: #c55f3b;
        --orange-dark: #a9482b;
        --sage: #7f9c7c;
        --line: #e6d7c5;
    }
    .stApp { background: var(--cream); color: var(--brown); }
    .main { background: var(--cream); }
    .block-container { max-width: 1180px; padding-top: 1.7rem; padding-bottom: 3rem; }
    h1, h2, h3, h4 { font-family: Georgia, 'Times New Roman', serif !important; color: var(--brown) !important; }
    h2, h3 { letter-spacing: -0.02em; }
    p, label, .stCaption, [data-testid="stMarkdownContainer"] { color: var(--muted-brown); }
    .hero {
        background: var(--orange); padding: 2.5rem 2.8rem 2.2rem;
        color: #fffaf2; margin-bottom: 1.8rem; border-left: 14px solid var(--brown);
        box-shadow: 0 10px 0 rgba(62, 43, 37, .08);
    }
    .hero .eyebrow { color: #f8ddc9; font-weight: 700; letter-spacing: .22em; text-transform: uppercase; font-size: .78rem; }
    .hero h1 { margin: .35rem 0 .4rem 0; font-size: 3.1rem; color: #fffaf2 !important; }
    .hero p { margin: 0; color: #fffaf2; font-size: 1.08rem; max-width: 720px; }
    .section-label { color: var(--orange-dark); font-size: .78rem; font-weight: 800; letter-spacing: .2em; text-transform: uppercase; margin-top: .4rem; }
    .status-block { background: #405f4b; color: #fffaf2; padding: 1.1rem 1.35rem; margin: .5rem 0 1rem; }
    .status-block strong { color: #f5d6bd; }
    [data-testid="stForm"] { background: var(--paper); border: 1px solid var(--line); padding: 1.35rem 1.5rem 1rem; }
    [data-testid="stTextInput"] input, [data-testid="stSelectbox"] div[data-baseweb="select"] > div {
        background: #fffaf4; border-color: var(--line); color: var(--brown);
    }
    [data-testid="stFileUploader"] section { background: #fffaf4; border-color: var(--line); }
    [data-testid="stFormSubmitButton"] button, .stButton button {
        background: var(--orange); color: white; border: 0; border-radius: 0;
        font-weight: 700; padding: .65rem 1rem;
    }
    [data-testid="stFormSubmitButton"] button:hover, .stButton button:hover { background: var(--orange-dark); color: white; }
    [data-testid="stDataFrame"] { border: 1px solid var(--line); }
    .profile-shell { display: flex; gap: 1rem; margin: 1.1rem 0 1.6rem; }
    .profile-panel { border: 1px solid var(--line); background: var(--paper); padding: 1.25rem; flex: 1; }
    .profile-panel.green { background: #405f4b; color: #fffaf2; border-color: #405f4b; }
    .profile-kicker { color: var(--orange); font-size: .76rem; font-weight: 800; letter-spacing: .2em; text-transform: uppercase; margin-bottom: .8rem; }
    .green .profile-kicker { color: #f3d4bb; }
    .review-item { display: flex; align-items: center; gap: .8rem; background: #f5eee5; padding: .8rem; margin: .55rem 0; }
    .review-number { min-width: 2rem; height: 2rem; border-radius: 50%; display: grid; place-items: center; background: var(--orange); color: white; font-weight: 800; }
    .review-number.sage { background: var(--sage); }
    .review-copy strong { display: block; color: var(--brown); font-family: Georgia, 'Times New Roman', serif; font-size: 1.03rem; }
    .review-copy span { color: var(--muted-brown); font-size: .86rem; }
    .review-mark { margin-left: auto; min-width: 2rem; height: 2rem; border-radius: 50%; display: grid; place-items: center; color: white; font-weight: 900; font-size: 1.2rem; }
    .review-mark.yes { background: #3c9f57; }
    .review-mark.no { background: #c73b2f; }
    .review-mark.pending { background: #f5bb22; color: var(--brown); }
    .profile-field { background: #fffaf4; color: var(--brown); padding: .55rem .85rem; margin: .45rem 0; border-radius: 4px; }
    .profile-field strong { display: block; font-family: Georgia, 'Times New Roman', serif; font-size: 1.05rem; }
    .profile-field span { color: var(--muted-brown); font-size: .82rem; }
    .med-list-pill { background: #405f4b; color: #fffaf2; border-radius: 999px; padding: .75rem 1.8rem; text-align: center; font-weight: 700; margin-top: .4rem; }
    .dashboard-list { border: 1px solid var(--line); background: var(--paper); padding: 1.35rem 1.25rem; min-height: 100%; }
    .dashboard-green { background: #405f4b; color: #fffaf2; padding: 1.5rem 1.35rem; min-height: 100%; }
    .dashboard-kicker { color: var(--orange); font-size: .76rem; font-weight: 800; letter-spacing: .2em; text-transform: uppercase; }
    .dashboard-green .dashboard-kicker { color: #f3d4bb; }
    .dashboard-name { background: #fffaf4; border: 1px solid var(--line); color: var(--brown); border-radius: 7px; padding: .7rem 1rem; margin: .7rem 0; font-family: Georgia, 'Times New Roman', serif; font-size: 1.25rem; font-weight: 700; }
    .dashboard-list-hint { text-align: right; color: var(--muted-brown); font-size: .84rem; font-weight: 700; margin: -.2rem 0 .7rem; }
    .dashboard-med { display: flex; align-items: center; justify-content: space-between; gap: .8rem; background: #f5eee5; padding: .75rem; margin: .5rem 0; }
    .dashboard-med > div:last-child { order: 1; }
    .dashboard-dot { order: 2; width: 2.4rem; height: 2.4rem; border-radius: 50%; flex: 0 0 2.4rem; }
    .dashboard-dot.green { background: #5aa24f; }
    .dashboard-dot.yellow { background: #ecb525; }
    .dashboard-dot.red { background: #c83a2e; }
    .dashboard-med strong { display: block; font-family: Georgia, 'Times New Roman', serif; font-size: 1.08rem; color: var(--brown); }
    .dashboard-med span { color: var(--muted-brown); font-size: .86rem; }
    .medication-link-box { display: flex; flex-direction: row; flex-wrap: nowrap !important; align-items: center; justify-content: space-between; gap: 1.2rem; width: 100%; box-sizing: border-box; background: #fffaf4; border: 1px solid var(--line); border-radius: 0; padding: .72rem 1.25rem; margin: .28rem 0; min-height: 4.2rem; color: var(--brown); text-decoration: none !important; overflow: visible; }
    .medication-link-box:hover { background: #fffdf9; border-color: #d9c4ad; }
    .medication-link-dot { display: block; width: 3rem; height: 3rem; flex: 0 0 3rem; border-radius: 50%; margin: 0; align-self: center; }
    .medication-link-dot.green { background: #5aa24f; }
    .medication-link-dot.yellow { background: #ecb525; }
    .medication-link-dot.red { background: #c83a2e; }
    .medication-link-copy { min-width: 0; flex: 1 1 auto; display: flex; flex-direction: column; align-items: flex-start; white-space: nowrap; }
    .medication-link-copy strong { display: block; font-family: Georgia, 'Times New Roman', serif; font-size: 1.45rem; color: var(--brown); line-height: 1.1; white-space: nowrap; overflow: visible; text-overflow: clip; }
    .medication-link-copy span { display: block; color: var(--muted-brown); font-size: .86rem; line-height: 1.25; white-space: normal; }
    .dashboard-green h2 { color: #fffaf2 !important; margin-top: .5rem; }
    .dose-alert { display: flex; align-items: center; gap: .7rem; background: #fffaf4; color: var(--brown); padding: .75rem; margin: .65rem 0; border-radius: 8px; }
    .dose-alert strong { display: block; font-family: Georgia, 'Times New Roman', serif; font-size: 1.08rem; }
    .dose-alert span { color: var(--muted-brown); font-size: .85rem; }
    .dose-dot { width: .9rem; height: .9rem; border-radius: 50%; background: #5aa24f; flex: 0 0 .9rem; }
    .dose-dot.yellow { background: #ecb525; }
    .dose-dot.red { background: #c83a2e; }
    hr { border-color: var(--line); }
    </style>
    """,
    unsafe_allow_html=True,
)

if "current_page" not in st.session_state:
    st.session_state.current_page = "dashboard"
if "selected_medication_index" not in st.session_state:
    st.session_state.selected_medication_index = None

if "medication_index" in st.query_params:
    try:
        requested_index = int(st.query_params["medication_index"])
        if 0 <= requested_index < len(st.session_state.medication_names):
            st.session_state.selected_medication_index = requested_index
            st.session_state.current_page = "profile"
    except (TypeError, ValueError):
        pass
    st.query_params.clear()


@st.fragment(run_every="60s")
def render_dashboard_page() -> None:
    products = load_fda_products()
    st.markdown('<div class="section-label">User dashboard</div>', unsafe_allow_html=True)
    heading, action = st.columns([3, 1])
    with heading:
        st.markdown("### Your medications at a glance")
    with action:
        if st.button("Add a medication  ›", type="primary", use_container_width=True):
            st.session_state.current_page = "add"
            st.rerun()

    with st.expander("UserProfile: preferred medication times"):
        st.caption("These times supply the Morning, Mid-day, and Night options for once-a-day medications.")
        profile_times = st.session_state.user_profile.iloc[0]
        morning_col, midday_col, night_col = st.columns(3)
        with morning_col:
            preferred_morning = st.time_input("Preferred morning", value=profile_times["preferredmorning"], key="preferredmorning_input")
        with midday_col:
            preferred_midday = st.time_input("Preferred mid-day", value=profile_times["preferredmidday"], key="preferredmidday_input")
        with night_col:
            preferred_night = st.time_input("Preferred night", value=profile_times["preferrednight"], key="preferrednight_input")
        if st.button("Save preferred times", key="save_preferred_times"):
            save_user_profile_times(preferred_morning, preferred_midday, preferred_night)
            st.success("Preferred medication times saved.")

    dashboard_left, dashboard_right = st.columns([1, 1], gap="medium")
    now = datetime.now()
    with dashboard_left:
        medication_rows = []
        if not st.session_state.medication_names:
            st.info("No medications have been added yet. Select Add a medication to begin.")
        for index, name in enumerate(st.session_state.medication_names):
            record = st.session_state.medication_profile.iloc[index]
            approval = fda_match(name, products)
            dosage = dosage_match(name, str(record["Dosage"]), products)
            if approval["status"] == "Not found in FDA Products" or dosage["status"] == "Not within FDA recommended strength":
                marker = "red"
            elif approval["status"] != "Found in FDA Products" or dosage["status"] != "Same or less than FDA strength":
                marker = "yellow"
            else:
                marker = "green"
            if st.session_state.healthcare_provider_approved.get(name, False):
                marker = "yellow"
            marker_message = {
                "green": "Good to take",
                "yellow": "Caution: Check warning before taking medication",
                "red": 'Check with your Healthcare Provider before taking. If approved by Healthcare Provider, override warning in Medication Profile page by clicking "Approved by Healthcare Provider".',
            }[marker]
            safe_name = escape(str(name))
            safe_marker_message = escape(marker_message)
            medication_rows.append(
                f'<a class="medication-link-box" href="?medication_index={index}">'
                f'<div class="medication-link-copy"><strong>{safe_name}</strong><span>{safe_marker_message}</span></div>'
                f'<div class="medication-link-dot {marker}"></div>'
                '</a>',
            )
        dashboard_list_html = (
            '<div class="dashboard-list">'
            '<div class="dashboard-kicker">Medication list for</div>'
            '<div class="dashboard-name">Your medication profile</div>'
            '<div class="dashboard-list-hint">Tap a row for its profile ›</div>'
            '<div class="medication-rows">'
            + "".join(medication_rows)
            + '</div></div>'
        )
        st.markdown(dashboard_list_html, unsafe_allow_html=True)

    with dashboard_right:
        st.markdown('<div class="dashboard-green"><div class="dashboard-kicker">Notification when a dose is due</div><h2>Time to take your medication</h2>', unsafe_allow_html=True)
        due_medications = []
        for name in st.session_state.medication_names:
            reminder_times = medication_reminder_times(name)
            for reminder_index, reminder_time in enumerate(reminder_times):
                action_state = st.session_state.reminder_actions.get(name, {}).get(
                    reminder_index, {"status": "active", "until": None}
                )
                snooze_until = action_state.get("until")
                if action_state.get("status") == "taken":
                    continue
                if snooze_until and now < snooze_until:
                    continue
                if now.hour == reminder_time.hour and now.minute == reminder_time.minute:
                    due_medications.append((name, reminder_time, reminder_index))

        if not due_medications:
            if st.session_state.medication_names:
                empty_message = "No medications are due right now."
            else:
                empty_message = "Your dose notifications will appear here after you add a medication."
            st.markdown(f'<p style="color:#f3d4bb;">{empty_message}</p>', unsafe_allow_html=True)

        for name, reminder_time, reminder_index in due_medications:
            alert_text, dot_class = f"Due now · {reminder_time.strftime('%I:%M %p')}", "red"
            dose_row = st.columns([0.12, 1.65, 0.8, 0.8])
            with dose_row[0]:
                st.markdown(f'<div class="dose-dot {dot_class}" style="margin-top:.7rem;"></div>', unsafe_allow_html=True)
            with dose_row[1]:
                st.markdown(f'<div class="dose-alert" style="margin:0;"><div><strong>{escape(name)}</strong><span>{escape(alert_text)}</span></div></div>', unsafe_allow_html=True)
            with dose_row[2]:
                if st.button("Took It", key=f"dashboard_took_{name}_{reminder_index}", use_container_width=True):
                    st.session_state.reminder_actions[name][reminder_index] = {"status": "taken", "until": None}
                    st.session_state.snooze_open[f"{name}_{reminder_index}"] = False
                    st.rerun()
            with dose_row[3]:
                snooze_key = f"{name}_{reminder_index}"
                if not st.session_state.snooze_open.get(snooze_key, False):
                    if st.button("Snooze", key=f"dashboard_snooze_{name}_{reminder_index}", use_container_width=True):
                        st.session_state.snooze_open[snooze_key] = True
                        st.rerun()
                else:
                    snooze_minutes = st.selectbox(
                        f"Snooze duration for {name}",
                        [0, 5, 10, 20, 30, 60],
                        format_func=lambda minutes: "Choose time" if minutes == 0 else (f"{minutes} min" if minutes < 60 else "1 hour"),
                        index=0,
                        label_visibility="collapsed",
                    )
                    if snooze_minutes:
                        st.session_state.reminder_actions[name][reminder_index] = {"status": "snoozed", "until": datetime.now() + timedelta(minutes=snooze_minutes)}
                        st.session_state.snooze_open[snooze_key] = False
                        st.rerun()
        st.markdown('<p style="color:#f3d4bb; margin-top:1rem;">Tapping “Took it” clears that medication’s dose alert.</p></div>', unsafe_allow_html=True)


def render_add_medication_page() -> None:
    st.markdown('<div class="section-label">Medication input</div>', unsafe_allow_html=True)
    st.markdown("### Enter your medication details")
    if st.button("‹ Back to dashboard"):
        st.session_state.current_page = "dashboard"
        st.rerun()
    with st.form("medication_form", clear_on_submit=True):
        medication_name = st.text_input("Medication name", placeholder="Generic or brand name, such as ibuprofen or Advil")
        medication_type = st.selectbox("Medication Type", ["Prescription", "Over the counter"])
        dosage = st.text_input("Dosage", placeholder="Strength on the label, such as 200 mg or 5 mg/5 mL")
        route = st.selectbox("Route", ["By mouth", "Topical", "Inhaled", "Injection", "Eye", "Ear", "Nasal", "Other"])
        frequency = st.text_input("Frequency", placeholder="How often to take it, such as once daily or every 6 hours")
        time_slots, reminder_times, reminder_error = render_reminder_blocks("add_reminder")
        st.caption("Only enter the time you need to take this medication.")
        uploaded_image = st.file_uploader("Clear picture of the pill, liquid bottle, or inhaler", type=["png", "jpg", "jpeg", "webp"])
        submitted = st.form_submit_button("Save medication", type="primary", use_container_width=True)
    if submitted:
        missing = []
        if not medication_name.strip(): missing.append("medication name")
        if not dosage.strip(): missing.append("dosage")
        if not frequency.strip(): missing.append("frequency")
        if reminder_error: missing.append(reminder_error)
        if uploaded_image is None: missing.append("medication image")
        if missing:
            st.error("Please provide: " + ", ".join(missing) + ".")
        else:
            add_medication(medication_name.strip(), medication_type, dosage.strip(), route, frequency.strip(), reminder_times, uploaded_image.name, uploaded_image.getvalue(), time_slots=time_slots)
            st.session_state.selected_medication_index = len(st.session_state.medication_names) - 1
            st.session_state.current_page = "profile"
            st.rerun()


def render_edit_medication_page() -> None:
    index = st.session_state.selected_medication_index
    if index is None or not (0 <= index < len(st.session_state.medication_names)):
        st.session_state.current_page = "dashboard"
        st.rerun()

    old_name = st.session_state.medication_names[index]
    record = st.session_state.medication_profile.iloc[index]
    current_frequency = str(record["Frequency"])
    current_slot = st.session_state.medication_time_slots.get(old_name)
    current_reminders = st.session_state.medication_reminder_times.get(old_name, [time(8, 0)])
    if not isinstance(current_reminders, list):
        current_reminders = [current_reminders]
    current_slots = st.session_state.medication_time_slots.get(old_name, ["Reminder 1"])
    if not isinstance(current_slots, list):
        current_slots = [current_slots]

    st.markdown('<div class="section-label">Edit medication</div>', unsafe_allow_html=True)
    st.markdown(f"### Update {escape(old_name)}")
    if st.button("‹ Back to medication profile"):
        st.session_state.current_page = "profile"
        st.rerun()

    with st.form(f"edit_medication_form_{index}"):
        medication_name = st.text_input("Medication name", value=old_name)
        medication_type_options = ["Prescription", "Over the counter"]
        medication_type = st.selectbox(
            "Medication Type",
            medication_type_options,
            index=medication_type_options.index(str(record["Medication Type"])) if str(record["Medication Type"]) in medication_type_options else 0,
        )
        dosage = st.text_input("Dosage", value=str(record["Dosage"]))
        route_options = ["By mouth", "Topical", "Inhaled", "Injection", "Eye", "Ear", "Nasal", "Other"]
        route = st.selectbox(
            "Route",
            route_options,
            index=route_options.index(str(record["Route"])) if str(record["Route"]) in route_options else 0,
        )
        frequency = st.text_input("Frequency", value=current_frequency)
        time_slot = None
        edit_slots = current_slots if all(slot in REMINDER_LABELS for slot in current_slots) else ["Reminder 1"]
        time_slots, reminder_times, reminder_error = render_reminder_blocks(
            f"edit_reminder_{index}",
            current_slot=edit_slots,
            current_time=current_reminders,
        )
        st.caption("Only enter the time you need to take this medication.")
        uploaded_image = st.file_uploader(
            "Replace medication image (optional)",
            type=["png", "jpg", "jpeg", "webp"],
        )
        submitted = st.form_submit_button("Save changes", type="primary", use_container_width=True)

    if submitted:
        missing = []
        if not medication_name.strip(): missing.append("medication name")
        if not dosage.strip(): missing.append("dosage")
        if not frequency.strip(): missing.append("frequency")
        if reminder_error: missing.append(reminder_error)
        if missing:
            st.error("Please provide: " + ", ".join(missing) + ".")
        else:
            update_medication(
                index,
                old_name,
                medication_name.strip(),
                medication_type,
                dosage.strip(),
                route,
                frequency.strip(),
                reminder_times,
                time_slots,
                uploaded_image.name if uploaded_image else None,
                uploaded_image.getvalue() if uploaded_image else None,
            )
            st.session_state.current_page = "profile"
            st.rerun()


def render_profile_page() -> None:
    products = load_fda_products()
    heading, action = st.columns([3, 1])
    with heading:
        st.markdown('<div class="section-label">Medication profile</div>', unsafe_allow_html=True)
        st.markdown("### Every medication gets its own profile")
    with action:
        if st.button("‹ Return to user dashboard", use_container_width=True):
            st.session_state.current_page = "dashboard"
            st.rerun()
    if st.button("Add another medication", type="primary"):
        st.session_state.selected_medication_index = None
        st.session_state.current_page = "add"
        st.rerun()

    selected_index = st.session_state.selected_medication_index
    profile_indices = [selected_index] if selected_index is not None else list(range(len(st.session_state.medication_names)))
    for index in profile_indices:
        name = st.session_state.medication_names[index]
        record = st.session_state.medication_profile.iloc[index]
        result = fda_match(name, products)
        dosage_result = dosage_match(name, str(record["Dosage"]), products)
        provider_approved = st.session_state.healthcare_provider_approved.get(name, False)
        red_approval = result["status"] == "Not found in FDA Products"
        red_dosage = dosage_result["status"] == "Not within FDA recommended strength"
        if result["status"] == "Found in FDA Products":
            approval_mark, approval_class, approval_detail = "✓", "yes", "Medication name found in FDA Products."
        elif result["status"] == "Not found in FDA Products":
            approval_mark, approval_class, approval_detail = "×", "no", "Medication name was not found in FDA Products."
        else:
            approval_mark, approval_class, approval_detail = "!", "pending", "Add Products.csv to complete this check."
        if dosage_result["status"] == "Same or less than FDA strength":
            dosage_mark, dosage_class, dosage_detail = "✓", "yes", dosage_result["detail"]
        elif dosage_result["status"] == "Not within FDA recommended strength":
            dosage_mark, dosage_class, dosage_detail = "×", "no", dosage_result["detail"]
        else:
            dosage_mark, dosage_class, dosage_detail = "!", "pending", dosage_result["detail"] or dosage_result["status"]

        if provider_approved:
            if red_approval:
                approval_mark, approval_class, approval_detail = "!", "pending", "Approved by Healthcare Provider; manual override recorded."
            if red_dosage:
                dosage_mark, dosage_class, dosage_detail = "!", "pending", "Approved by Healthcare Provider; manual override recorded."

        record_values = {key: escape(str(record[key])) for key in ["Medication Type", "Dosage", "Route", "Frequency"]}
        medication_image = st.session_state.medication_images.get(name)
        selected_slots = st.session_state.medication_time_slots.get(name, [])
        selected_times = medication_reminder_times(name)
        if not isinstance(selected_slots, list):
            selected_slots = [selected_slots]
        preferred_time_field = ""
        if selected_slots:
            reminder_text = " · ".join(
                f"{escape(slot)} · {selected_times[position].strftime('%I:%M %p')}"
                for position, slot in enumerate(selected_slots)
                if position < len(selected_times)
            )
            preferred_time_field = f'<div class="profile-field"><strong>{reminder_text}</strong><span>Reminder time(s)</span></div>'
        left_profile, right_profile = st.columns([1, 1], gap="medium")
        with left_profile:
            st.markdown('<div class="profile-panel"><div class="profile-kicker">Each profile answers</div>', unsafe_allow_html=True)
            st.markdown(f'''<div class="review-item"><div class="review-number">1</div><div class="review-copy"><strong>Is it FDA approved?</strong><span>{escape(approval_detail)}</span></div><div class="review-mark {approval_class}">{approval_mark}</div></div>''', unsafe_allow_html=True)
            if red_approval and not provider_approved:
                if st.button("Approved by Healthcare Provider", key=f"approve_fda_{index}", use_container_width=True):
                    approve_medication(name, index)
                    st.rerun()
            st.markdown(f'''<div class="review-item"><div class="review-number sage">2</div><div class="review-copy"><strong>Is the dosage safe?</strong><span>{escape(dosage_detail)}</span></div><div class="review-mark {dosage_class}">{dosage_mark}</div></div>''', unsafe_allow_html=True)
            if red_dosage and not provider_approved:
                if st.button("Approved by Healthcare Provider", key=f"approve_dosage_{index}", use_container_width=True):
                    approve_medication(name, index)
                    st.rerun()
            st.markdown('''<div class="review-item"><div class="review-number">3</div><div class="review-copy"><strong>What are the interactions?</strong><span>DailyMed interaction review is pending.</span></div><div class="review-mark pending">!</div></div>
            <div class="review-item"><div class="review-number sage">4</div><div class="review-copy"><strong>Are there warnings?</strong><span>Healthcare provider review is recommended.</span></div><div class="review-mark pending">!</div></div></div>''', unsafe_allow_html=True)
        with right_profile:
            st.markdown(
                f'''<div class="profile-panel green"><div class="profile-kicker">Add it from the bottle</div><div class="profile-field"><strong>{escape(name)}</strong><span>Medication name</span></div><div class="profile-field"><strong>{record_values["Medication Type"]}</strong><span>Medication type</span></div><div class="profile-field"><strong>{record_values["Dosage"]}</strong><span>Dosage</span></div><div class="profile-field"><strong>{record_values["Route"]}</strong><span>Route</span></div><div class="profile-field"><strong>{record_values["Frequency"]}</strong><span>Frequency</span></div>{preferred_time_field}</div>''',
                unsafe_allow_html=True,
            )
            if medication_image:
                st.image(BytesIO(medication_image["bytes"]), caption=f"{name} · {medication_image['name']}", use_container_width=True)

            if provider_approved:
                st.success("Approved by Healthcare Provider")

            edit_button, remove_button = st.columns(2)
            with edit_button:
                if st.button("Edit Medication", key=f"edit_medication_{index}", use_container_width=True):
                    st.session_state.current_page = "edit"
                    st.rerun()
            with remove_button:
                if st.button("Remove medication", key=f"remove_medication_{index}", use_container_width=True):
                    remove_medication(name, index)
                    st.session_state.selected_medication_index = None
                    st.session_state.current_page = "dashboard"
                    st.rerun()


if st.session_state.current_page == "dashboard":
    render_dashboard_page()
elif st.session_state.current_page == "add":
    render_add_medication_page()
elif st.session_state.current_page == "edit":
    render_edit_medication_page()
else:
    render_profile_page()
st.stop()

st.markdown(
    """
    <div class="hero">
        <div class="eyebrow">BDA / GEOG594 · San Diego State University</div>
        <h1>Prescription Pilot</h1>
        <p>Your personal co-pilot for organizing prescription information and medication management.</p>
    </div>
    """,
    unsafe_allow_html=True,
)

if st.session_state.medication_profile.empty:
    input_area = st.container()
else:
    input_area = st.expander("Add another medication", expanded=False)

with input_area:
    st.markdown('<div class="section-label">Medication input</div>', unsafe_allow_html=True)
    st.markdown("### Enter your medication details")
    st.caption("Enter the information exactly as it appears on the medication label.")

    with st.form("medication_form", clear_on_submit=True):
        medication_name = st.text_input(
            "Medication name",
            placeholder="Generic or brand name, such as ibuprofen or Advil",
        )
        medication_type = st.selectbox(
            "Medication Type",
            ["Prescription", "Over the counter"],
        )

        dosage = st.text_input(
            "Dosage",
            placeholder="Strength on the label, such as 200 mg or 5 mg/5 mL",
        )
        route = st.selectbox(
            "Route",
            ["By mouth", "Topical", "Inhaled", "Injection", "Eye", "Ear", "Nasal", "Other"],
        )
        frequency = st.text_input(
            "Frequency",
            placeholder="How often to take it, such as once daily or every 6 hours",
        )
        time_slots, reminder_times, reminder_error = render_reminder_blocks("legacy_add_reminder")
        st.caption("Only enter the time you need to take this medication.")
        uploaded_image = st.file_uploader(
            "Clear picture of the pill, liquid bottle, or inhaler",
            type=["png", "jpg", "jpeg", "webp"],
            help="A clear image will help with the later medication review workflow.",
        )

        submitted = st.form_submit_button("Add to MedicationProfile", type="primary", use_container_width=True)

    if submitted:
        missing = []
        if not medication_name.strip():
            missing.append("medication name")
        if not dosage.strip():
            missing.append("dosage")
        if not frequency.strip():
            missing.append("frequency")
        if reminder_error:
            missing.append(reminder_error)
        if uploaded_image is None:
            missing.append("medication image")

        if missing:
            st.error("Please provide: " + ", ".join(missing) + ".")
        else:
            add_medication(
                name=medication_name.strip(),
                medication_type=medication_type,
                dosage=dosage.strip(),
                route=route,
                frequency=frequency.strip(),
                reminder_times=reminder_times,
                image_name=uploaded_image.name,
                image_bytes=uploaded_image.getvalue(),
                time_slots=time_slots,
            )
            st.success(f"{medication_name.strip()} was added to the medication profile.")

if st.session_state.medication_profile.empty:
    st.info("No medications have been added yet. Complete the form above to create the first row.")
else:
    products = load_fda_products()

    st.markdown('<div class="section-label">User dashboard</div>', unsafe_allow_html=True)
    dashboard_heading, dashboard_action = st.columns([3, 1])
    with dashboard_heading:
        st.markdown("### Your medications at a glance")
    with dashboard_action:
        st.markdown('<div class="med-list-pill" style="background:#c55f3b;">Medication list &nbsp;›</div>', unsafe_allow_html=True)

    dashboard_left, dashboard_right = st.columns([1, 1], gap="medium")
    now = datetime.now()

    with dashboard_left:
        st.markdown(
            '<div class="dashboard-list"><div class="dashboard-kicker">Medication list for</div>'
            '<div class="dashboard-name">Your medication profile</div>',
            unsafe_allow_html=True,
        )
        for index, name in enumerate(st.session_state.medication_names):
            approval = fda_match(name, products)
            dosage = dosage_match(name, str(st.session_state.medication_profile.iloc[index]["Dosage"]), products)
            if approval["status"] == "Not found in FDA Products" or dosage["status"] == "Not within FDA recommended strength":
                marker = "red"
            elif approval["status"] != "Found in FDA Products" or dosage["status"] != "Same or less than FDA strength":
                marker = "yellow"
            else:
                marker = "green"
            marker_message = {
                "green": "Good to take",
                "yellow": "Caution: Check warning before taking medication",
                "red": 'Check with your Healthcare Provider before taking. If approved by Healthcare Provider, override warning in Medication Profile page by clicking "Approved by Healthcare Provider".',
            }[marker]
            safe_name = escape(name)
            safe_marker_message = escape(marker_message)
            st.markdown(
                f'<a class="medication-link-box" href="?medication_index={index}">'
                f'<div class="medication-link-copy"><strong>{safe_name}</strong><span>{safe_marker_message}</span></div>'
                f'<div class="medication-link-dot {marker}"></div>'
                '</a>',
                unsafe_allow_html=True,
            )
        st.markdown('</div>', unsafe_allow_html=True)

    with dashboard_right:
        st.markdown(
            '<div class="dashboard-green"><div class="dashboard-kicker">Notification when a dose is due</div>'
            '<h2>Time to take your medication</h2>',
            unsafe_allow_html=True,
        )
        for name in st.session_state.medication_names:
            reminder_time = st.session_state.medication_reminder_times.get(name, time(8, 0))
            action = st.session_state.reminder_actions.get(name, {"status": "active", "until": None})
            snooze_until = action.get("until")
            if action.get("status") == "taken":
                st.markdown(
                    f'<div class="dose-alert"><div class="dose-dot"></div><div><strong>{escape(name)}</strong>'
                    '<span>Dose recorded for this session.</span></div></div>',
                    unsafe_allow_html=True,
                )
                continue

            due = now.hour == reminder_time.hour and now.minute == reminder_time.minute
            if snooze_until and now < snooze_until:
                alert_text = f"Snoozed until {snooze_until.strftime('%I:%M %p')}"
                dot_class = "yellow"
            elif due:
                alert_text = f"Due now · {reminder_time.strftime('%I:%M %p')}"
                dot_class = "red"
            else:
                alert_text = f"Scheduled for {reminder_time.strftime('%I:%M %p')}"
                dot_class = "green"

            st.markdown(
                f'<div class="dose-alert"><div class="dose-dot {dot_class}"></div><div><strong>{escape(name)}</strong>'
                f'<span>{escape(alert_text)}</span></div></div>',
                unsafe_allow_html=True,
            )
            dose_buttons = st.columns([1, 1])
            with dose_buttons[0]:
                if st.button("Took it", key=f"took_{name}", use_container_width=True):
                    st.session_state.reminder_actions[name] = {"status": "taken", "until": None}
                    st.rerun()
            with dose_buttons[1]:
                if st.button("Snooze 10 min", key=f"snooze_{name}", use_container_width=True):
                    st.session_state.reminder_actions[name] = {
                        "status": "snoozed",
                        "until": datetime.now() + timedelta(minutes=10),
                    }
                    st.rerun()
        st.markdown(
            '<p style="color:#f3d4bb; margin-top:1rem;">Tapping “Took it” clears that medication’s dose alert.</p></div>',
            unsafe_allow_html=True,
        )

    st.markdown('<div class="section-label">Medication profile</div>', unsafe_allow_html=True)
    profile_heading, profile_action = st.columns([3, 1])
    with profile_heading:
        st.markdown("### Every medication gets its own profile")
    with profile_action:
        st.markdown('<div class="med-list-pill">‹ &nbsp;Medication list</div>', unsafe_allow_html=True)

    for index, name in enumerate(st.session_state.medication_names):
        record = st.session_state.medication_profile.iloc[index]
        result = fda_match(name, products)
        dosage_result = dosage_match(name, str(record["Dosage"]), products)
        status = str(result["status"])
        if status == "Found in FDA Products":
            approval_mark = "✓"
            approval_class = "yes"
            approval_detail = "Medication name found in FDA Products."
        elif status == "Not found in FDA Products":
            approval_mark = "×"
            approval_class = "no"
            approval_detail = "Medication name was not found in FDA Products."
        else:
            approval_mark = "!"
            approval_class = "pending"
            approval_detail = "Add Products.csv to complete this check."

        dosage_status = dosage_result["status"]
        if dosage_status == "Same or less than FDA strength":
            dosage_mark = "✓"
            dosage_class = "yes"
            dosage_detail = dosage_result["detail"]
        elif dosage_status == "Not within FDA recommended strength":
            dosage_mark = "×"
            dosage_class = "no"
            dosage_detail = dosage_result["detail"]
        else:
            dosage_mark = "!"
            dosage_class = "pending"
            dosage_detail = dosage_result["detail"] or dosage_status

        medication_image = st.session_state.medication_images.get(name)
        safe_name = escape(name)
        safe_type = escape(str(record["Medication Type"]))
        safe_dosage = escape(str(record["Dosage"]))
        safe_route = escape(str(record["Route"]))
        safe_frequency = escape(str(record["Frequency"]))
        safe_detail = escape(approval_detail)

        left_profile, right_profile = st.columns([1, 1], gap="medium")
        with left_profile:
            st.markdown(
                f'''<div class="profile-panel">
                <div class="profile-kicker">Each profile answers</div>
                <div class="review-item"><div class="review-number">1</div>
                <div class="review-copy"><strong>Is it FDA approved?</strong><span>{safe_detail}</span></div>
                <div class="review-mark {approval_class}">{approval_mark}</div></div>
                <div class="review-item"><div class="review-number sage">2</div>
                <div class="review-copy"><strong>Is the dosage safe?</strong><span>{escape(dosage_detail)}</span></div>
                <div class="review-mark {dosage_class}">{dosage_mark}</div></div>
                <div class="review-item"><div class="review-number">3</div>
                <div class="review-copy"><strong>What are the interactions?</strong><span>DailyMed interaction review is pending.</span></div>
                <div class="review-mark pending">!</div></div>
                <div class="review-item"><div class="review-number sage">4</div>
                <div class="review-copy"><strong>Are there warnings?</strong><span>Healthcare provider review is recommended.</span></div>
                <div class="review-mark pending">!</div></div>
                </div>''',
                unsafe_allow_html=True,
            )
        with right_profile:
            st.markdown(
                f'''<div class="profile-panel green">
                <div class="profile-kicker">Add it from the bottle</div>
                <div class="profile-field"><strong>{safe_name}</strong><span>Medication name</span></div>
                <div class="profile-field"><strong>{safe_type}</strong><span>Medication type</span></div>
                <div class="profile-field"><strong>{safe_dosage}</strong><span>Dosage</span></div>
                <div class="profile-field"><strong>{safe_route}</strong><span>Route</span></div>
                <div class="profile-field"><strong>{safe_frequency}</strong><span>Frequency</span></div>
                </div>''',
                unsafe_allow_html=True,
            )
            if medication_image:
                st.image(
                    BytesIO(medication_image["bytes"]),
                    caption=f"{name} · {medication_image['name']}",
                    use_container_width=True,
                )


