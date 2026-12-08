from __future__ import annotations

from datetime import datetime, time, timedelta
import base64
from html import escape
import mimetypes
from pathlib import Path
import re
import sqlite3
import json
import ast

import numpy as np
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components


st.set_page_config(
    page_title="Prescription Pilot | Medication Profile",
    page_icon="💊",
    layout="wide",
)


PROFILE_COLUMNS = ["Medication Type", "Dosage", "Route", "Frequency", "image"]
FDA_PRODUCTS_FILE = Path(__file__).parent / "data" / "Products.csv"
DATABASE_FILE = Path(__file__).parent / "prescription_pilot.db"
LOGIN_IMAGE_FILE = Path(__file__).parent / "Prescription_Pilot_Image.jpg"
DRUG_MAP_FILE = Path(__file__).parent / "data" / "my_drug_map.csv"  # exported by the side-effect analysis notebook
DRUG_MAP_SEARCH = [  # other places the notebook may have saved it
    DRUG_MAP_FILE,
    Path(__file__).parent / "my_drug_map.csv",
    Path(__file__).parent / "data_analysis" / "my_drug_map.csv",
    Path(__file__).parent / "src" / "data_analysis" / "my_drug_map.csv",
    Path(__file__).parent.parent / "data" / "my_drug_map.csv",
    Path(__file__).parent.parent / "src" / "data_analysis" / "my_drug_map.csv",
]
REMINDER_TIME_BLOCKS = ["Reminder 1", "Reminder 2", "Reminder 3", "Reminder 4", "Reminder 5", "Reminder 6"]
REMINDER_LABELS = [f"Reminder {number}" for number in range(1, 7)]
DAY_OF_WEEK_OPTIONS = [
    "All Days", "Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday",
]
DAY_OF_MONTH_OPTIONS = ["", *[str(day) for day in range(1, 32)]]
HOW_OFTEN_OPTIONS = [
    "Once", "Twice", "Three times", "Four times", "Every four", "Every six",
    "Every eight", "At bedtime", "Other",
]
RECURRENCE_OPTIONS = ["Hours", "Daily", "Weekly", "Monthly", "Other"]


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
            """CREATE TABLE IF NOT EXISTS Users (
                name TEXT PRIMARY KEY COLLATE NOCASE
            )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS MedicationProfile (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_name TEXT NOT NULL DEFAULT '',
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
        if "user_name" not in medication_columns:
            connection.execute(
                "ALTER TABLE MedicationProfile ADD COLUMN user_name TEXT NOT NULL DEFAULT ''"
            )

def find_account(name: str) -> str | None:
    create_database()
    with sqlite3.connect(DATABASE_FILE) as connection:
        row = connection.execute("SELECT name FROM Users WHERE name = ?", (name,)).fetchone()
    return row[0] if row else None


def create_user(name: str) -> bool:
    create_database()
    try:
        with sqlite3.connect(DATABASE_FILE) as connection:
            connection.execute("INSERT INTO Users (name) VALUES (?)", (name,))
    except sqlite3.IntegrityError:
        return False
    return True

def load_saved_state(user_name: str) -> tuple[pd.DataFrame, list[str], dict, dict, dict, dict]:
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
               FROM MedicationProfile WHERE user_name = ? ORDER BY id""",
               (user_name,),
        ).fetchall()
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
        if image_name and image_bytes:
            images[name] = {"name": image_name, "bytes": image_bytes}
        reminder_times[name] = saved_times_to_list(reminder_text)
        time_slots[name] = saved_slots_to_list(slot, len(reminder_times[name]))
        provider_approvals[name] = bool(approved)

    profile = pd.DataFrame(profile_rows, columns=PROFILE_COLUMNS)
    return profile, names, images, reminder_times, time_slots, provider_approvals


def initialize_state() -> None:
    """Load the logged-in user's medications into session state."""
    user_name = st.session_state.get("user_name")
    if not st.session_state.get("is_authenticated") or not user_name:
        return
    if st.session_state.get("state_loaded_for_user") != user_name:
        (
            st.session_state.medication_profile,
            st.session_state.medication_names,
            st.session_state.medication_images,
            st.session_state.medication_reminder_times,
            st.session_state.medication_time_slots,
            st.session_state.healthcare_provider_approved,
        ) = load_saved_state(user_name)
        st.session_state.state_loaded_for_user = user_name
        st.session_state.pop("reminder_actions", None)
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

@st.cache_data(show_spinner=False)
def load_medication_interactions() -> pd.DataFrame:
    """Load the DailyMed medication interaction dataset."""
    data_path = Path(__file__).resolve().parent/"data"/"cleaned_meds2.csv"
    if not data_path.exists():
        return pd.DataFrame()
    
    return pd.read_csv(
        data_path,
        dtype=str,
        low_memory=False,).fillna("")
def search_medication(search_term, med_data):
    """
    Allows a user to search brand and generic medication names and returns matching
    records with their associated drug interaction information.
    Prioritizes exact matches before partial matches.
    """
    # converting search term to lowercase
    search_term = search_term.lower().strip() 
    # searching for brand names
    # fillna('') handles missing values, str.lower() makes searches case insensitve, 
    brand_names = med_data['brand_names'].fillna('').str.lower().str.strip()
    generic_names = med_data['generic_names'].fillna('').str.lower().str.strip()
    
    exact_match = (
        (brand_names == search_term) | (generic_names == search_term)
    )
    # combine and use both search results
    search_results = med_data[exact_match]
    # if no exact matches exist, search for partial matches
    if search_results.empty:
        brand_match = brand_names.str.contains(search_term, regex=False)
        generic_match = generic_names.str.contains(search_term, regex=False)
        search_results = med_data[brand_match|generic_match]
    # remove completely identical records
    search_results = search_results.drop_duplicates(
        subset = ['brand_names', 'generic_names', 'active_ingredients', 'drug_interactions']
    )
    return search_results
def display_medication_info(search_results):
    """
    Extracts and displays relevant medication information from search results to the user.
    """

    # Extracting the medication information relevant to the user
    if search_results.empty: # Empty search result scenario
        return search_results
    medication_info = search_results[['brand_names', 'generic_names', 'active_ingredients', 'drug_interactions']]
    return medication_info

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


def dosage_components(value: str) -> tuple[str, str, str]:
    """Split a saved dosage into number, unit, and dose form fields."""
    match = re.match(
        r"^\s*(?P<number>\d+(?:\.\d+)?)\s*(?P<unit>[A-Za-zμ%]+)(?:\s+per\s+(?P<form>.+))?",
        str(value),
    )
    if not match:
        return "", "", ""
    return (
        match.group("number") or "",
        match.group("unit") or "",
        match.group("form") or "",
    )


def build_dosage(number: str, unit: str, dose_form: str) -> str:
    """Combine the three dosage inputs for storage and FDA comparison."""
    return f"{number.strip()} {unit.strip()} per {dose_form.strip()}".strip()


def build_frequency_direction(how_often: str, recurrence: str, day_of_week: str, day_of_month: str) -> str:
    """Combine frequency fields into the existing Frequency value."""
    return " · ".join(
        part.strip()
        for part in (how_often, recurrence, day_of_week, day_of_month)
        if part.strip()
    )


def split_route_direction(value: str) -> tuple[str, str, str]:
    """Split a saved How many/Unit/Route value for the edit form."""
    saved_value = str(value).strip()
    if " · " not in saved_value:
        return "", "", saved_value
    quantity_unit, route = saved_value.split(" · ", 1)
    quantity_parts = quantity_unit.rsplit(" ", 1)
    if len(quantity_parts) != 2:
        return "", "", route
    return quantity_parts[0], quantity_parts[1], route


def split_frequency_direction(value: str) -> tuple[str, str, str, str]:
    """Split a saved frequency value for the edit form."""
    parts = [part.strip() for part in str(value).split(" · ") if part.strip()]
    parts += [""] * (4 - len(parts))
    return parts[0], parts[1], parts[2], parts[3]


def recurrence_matches_current_day(value: str, current_datetime: datetime) -> bool:
    """Return whether the medication recurrence applies on today's date."""
    _, recurrence, day_of_week, day_of_month = split_frequency_direction(value)
    recurrence = recurrence.casefold()
    if recurrence in {"hours", "daily"}:
        return True
    if recurrence == "weekly":
        return day_of_week.casefold() in {"all days", current_datetime.strftime("%A").casefold()}
    if recurrence == "monthly":
        try:
            return int(day_of_month) == current_datetime.day
        except (TypeError, ValueError):
            return False
    return False


def recurrence_field_disabled_states(recurrence: str) -> tuple[bool, bool]:
    """Return disabled states for the weekday and month-day fields."""
    normalized = recurrence.strip().casefold()
    day_of_week_disabled = normalized in {"hours", "daily", "monthly"}
    day_of_month_disabled = normalized in {"hours", "daily", "weekly"}
    return day_of_week_disabled, day_of_month_disabled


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
    image_name: str | None = None,
    image_bytes: bytes | None = None,
    time_slots: list[str] | None = None,
) -> None:
    """Append one completed medication row to MedicationProfile for the logged-in user."""
    stored_image_name = image_name or ""
    stored_image_bytes = image_bytes or b""
    stored_time_slots = time_slots or []
    new_row = pd.DataFrame(
        [
            {
                "Medication Type": medication_type,
                "Dosage": dosage,
                "Route": route,
                "Frequency": frequency,
                "image": stored_image_name,
            }
        ],
        columns=PROFILE_COLUMNS,
    )
    st.session_state.medication_profile = pd.concat(
        [st.session_state.medication_profile, new_row], ignore_index=True
    )
    st.session_state.medication_names.append(name)
    if stored_image_name and stored_image_bytes:
        st.session_state.medication_images[name] = {
            "name": stored_image_name,
            "bytes": stored_image_bytes,
        }
    else:
        st.session_state.medication_images.pop(name, None)
    st.session_state.medication_reminder_times[name] = reminder_times
    st.session_state.reminder_actions[name] = {
        index: {"status": "active", "until": None}
        for index in range(len(reminder_times))
    }
    st.session_state.medication_time_slots[name] = stored_time_slots
    st.session_state.healthcare_provider_approved[name] = False
    with sqlite3.connect(DATABASE_FILE) as connection:
        connection.execute(
            """INSERT INTO MedicationProfile
               (user_name, medication_name, medication_type, dosage, route, frequency,
                image_name, image_bytes, reminder_time, time_slot)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (st.session_state.user_name, name, medication_type, dosage, route, frequency,
             stored_image_name, stored_image_bytes, times_to_storage(reminder_times),
             slots_to_storage(stored_time_slots)),
        )


def remove_medication(name: str, index: int) -> None:
    """Remove a medication from the database and the current session."""
    with sqlite3.connect(DATABASE_FILE) as connection:
        connection.execute(
            "DELETE FROM MedicationProfile WHERE id = (SELECT id FROM MedicationProfile WHERE user_name = ? ORDER BY id LIMIT 1 OFFSET ?)",
            (st.session_state.user_name, index),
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
    """Record healthcare-provider approval for one of the logged-in user's red-flagged medications."""
    with sqlite3.connect(DATABASE_FILE) as connection:
        connection.execute(
            """UPDATE MedicationProfile
               SET healthcare_provider_approved = 1
               WHERE id = (SELECT id FROM MedicationProfile WHERE user_name = ? ORDER BY id LIMIT 1 OFFSET ?)""",
            (st.session_state.user_name, index),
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
    """Update one of the logged-in user's MedicationProfile rows in SQLite and session state."""
    with sqlite3.connect(DATABASE_FILE) as connection:
        if image_name is None or image_bytes is None:
            connection.execute(
                """UPDATE MedicationProfile
                   SET medication_name = ?, medication_type = ?, dosage = ?, route = ?,
                       frequency = ?, image_name = ?, image_bytes = ?, reminder_time = ?, time_slot = ?, healthcare_provider_approved = 0
                   WHERE id = (SELECT id FROM MedicationProfile WHERE user_name = ? ORDER BY id LIMIT 1 OFFSET ?)""",
                (name, medication_type, dosage, route, frequency, image_name, image_bytes,
                 times_to_storage(reminder_times), slots_to_storage(time_slots),
                 st.session_state.user_name, index),
            )
        else:
            connection.execute(
                """UPDATE MedicationProfile
                   SET medication_name = ?, medication_type = ?, dosage = ?, route = ?,
                       frequency = ?, image_name = ?, image_bytes = ?, reminder_time = ?, time_slot = ?, healthcare_provider_approved = 0
                   WHERE id = (SELECT id FROM MedicationProfile WHERE user_name = ? ORDER BY id LIMIT 1 OFFSET ?)""",
                (name, medication_type, dosage, route, frequency, image_name, image_bytes,
                 times_to_storage(reminder_times), slots_to_storage(time_slots),
                 st.session_state.user_name, index),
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


def is_once_daily(frequency: str) -> bool:
    normalized = re.sub(r"[\s_-]+", " ", frequency.strip().casefold())
    return normalized in {
        "once a day", "once daily", "one time a day", "1 time a day", "daily", "every day"
    }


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


def render_medication_image(medication_image: dict, medication_name: str) -> None:
    """Display every medication image in a fixed 2-inch by 2-inch box."""
    image_bytes = medication_image["bytes"]
    image_name = medication_image["name"]
    mime_type = mimetypes.guess_type(image_name)[0] or "image/png"
    encoded_image = base64.b64encode(image_bytes).decode("ascii")
    caption = escape(f"{medication_name} · {image_name}")
    st.markdown(
        f'''<div class="medication-image-wrap">
                <img src="data:{mime_type};base64,{encoded_image}" alt="{escape(medication_name)} medication image">
                <div class="medication-image-caption">{caption}</div>
            </div>''',
        unsafe_allow_html=True,
    )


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
    .block-container { max-width: 1180px; padding-top: 4.5rem; padding-bottom: 3rem; }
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
        background: var(--orange); color: white; border: 0; border-radius: 6px;
        font-size: 1rem; line-height: 1.25rem; font-weight: 700; padding: .65rem 1rem;
        min-height: 2.55rem; box-sizing: border-box;
    }
    [data-testid="stButton"] button,
    [data-testid="stButton"] button *,
    [data-testid="stFormSubmitButton"] button,
    [data-testid="stFormSubmitButton"] button * {
        color: #ffffff !important;
        font-weight: 700 !important;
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
    .med-list-pill { background: #405f4b; color: #fff !important; border-radius: 999px; padding: .75rem 1.8rem; text-align: center; font-weight: 700; margin-top: .4rem; }
    .med-list-pill * { color: #fff !important; }
    .dashboard-list { border: 2px solid var(--line); background: var(--paper); padding: 1.35rem 1.25rem; min-height: 0; height: fit-content; align-self: flex-start; }
    .dashboard-green { background: #405f4b; color: #fffaf2; padding: 1.5rem 1.35rem; min-height: 100%; }
    .dashboard-kicker { color: var(--orange); font-size: .76rem; font-weight: 800; letter-spacing: .2em; text-transform: uppercase; }
    .dashboard-green .dashboard-kicker { color: #f3d4bb; }
    .dashboard-name { background: #fffaf4; border: 1px solid var(--line); color: var(--brown); border-radius: 7px; padding: .7rem 1rem; margin: .7rem 0; font-family: Georgia, 'Times New Roman', serif; font-size: 1.25rem; font-weight: 700; }
    .dashboard-list-hint { text-align: right; color: var(--muted-brown); font-size: .84rem; font-weight: 700; margin: -.2rem 0 .7rem; }
    [class*="st-key-dashboard-medication-list"] { border: 1px solid var(--line); background: var(--paper); padding: 1.35rem 1.25rem; }
    [class*="st-key-dashboard-medication-list"] .dashboard-kicker { margin-top: 0; }
    [class*="st-key-dashboard-medication-list"] .dashboard-name { margin-top: .7rem; }
    [class*="st-key-dashboard-medication-list"] .dashboard-list-hint { margin-bottom: .7rem; }
    .dashboard-med { display: flex; align-items: center; justify-content: space-between; gap: .8rem; background: #f5eee5; padding: .75rem; margin: .5rem 0; }
    .dashboard-med > div:last-child { order: 1; }
    .dashboard-dot { order: 2; width: 2.4rem; height: 2.4rem; border-radius: 50%; flex: 0 0 2.4rem; }
    .dashboard-dot.green { background: #5aa24f; }
    .dashboard-dot.yellow { background: #ecb525; }
    .dashboard-dot.red { background: #c83a2e; }
    .dashboard-med strong { display: block; font-family: Georgia, 'Times New Roman', serif; font-size: 1.08rem; color: var(--brown); }
    .dashboard-med span { color: var(--muted-brown); font-size: .86rem; }
    .medication-link-box { display: flex; flex-direction: row; flex-wrap: nowrap !important; align-items: center; justify-content: space-between; gap: 1rem; width: 100%; box-sizing: border-box; background: #fffaf4; border: 1px solid var(--line); border-radius: 0; padding: .35rem 1.25rem; margin: .28rem 0; min-height: 2rem; color: var(--brown); text-decoration: none !important; overflow: visible; }
    .medication-link-box:hover { background: #fffdf9; border-color: #d9c4ad; }
    .medication-link-dot { display: block; width: 1rem; height: 1rem; flex: 0 0 1rem; border-radius: 50%; margin: 0; align-self: center; }
    .medication-link-dot.green { background: #5aa24f; }
    .medication-link-dot.yellow { background: #ecb525; }
    .medication-link-dot.red { background: #c83a2e; }
    .medication-link-copy { min-width: 0; flex: 1 1 auto; display: flex; flex-direction: column; align-items: flex-start; white-space: nowrap; }
    .medication-link-copy strong { display: block; font-family: Georgia, 'Times New Roman', serif; font-size: 1rem; font-weight: 700; color: var(--brown); line-height: 1.05; white-space: nowrap; overflow: visible; text-overflow: clip; }
    .medication-link-copy span { display: block; color: var(--muted-brown); font-size: .86rem; line-height: 1.25; white-space: normal; }
    [class*="st-key-medication-row-"] { position: relative; margin: .28rem 0; }
    [class*="st-key-medication-row-"] [data-testid="stButton"] button {
        background: #fffaf4 !important; color: var(--brown) !important; border: 1px solid var(--line) !important;
        border-radius: 0 !important; padding: .1rem 3.25rem .1rem 1rem !important; min-height: 2rem !important;
        text-align: left !important; justify-content: flex-start !important; align-items: center !important;
    }
    [class*="st-key-medication-row-"] [data-testid="stButton"] button * { color: var(--brown) !important; }
    [class*="st-key-medication-row-"] [data-testid="stButton"] button > div { width: 100% !important; justify-content: flex-start !important; text-align: left !important; }
    [class*="st-key-medication-row-"] [data-testid="stButton"] button > div > p { width: 100% !important; }
    [class*="st-key-medication-row-"] [data-testid="stButton"] button p { margin: 0 !important; text-align: left !important; line-height: 1.05 !important; }
    [class*="st-key-medication-row-"] [data-testid="stButton"] button strong { display: block; font-family: Georgia, 'Times New Roman', serif; font-size: 1rem; line-height: 1; }
    [class*="st-key-medication-row-green"]::after,
    [class*="st-key-medication-row-yellow"]::after,
    [class*="st-key-medication-row-red"]::after {
        content: ""; position: absolute; right: 1.25rem; top: 50%; transform: translateY(-50%);
        width: 1rem; height: 1rem; border-radius: 50%; pointer-events: none;
    }
    [class*="st-key-medication-row-green"]::after { background: #5aa24f; }
    [class*="st-key-medication-row-yellow"]::after { background: #ecb525; }
    [class*="st-key-medication-row-red"]::after { background: #c83a2e; }
    .dashboard-add-link { display: block; background: var(--orange); color: #fff !important; padding: .65rem 1rem; border-radius: 6px; text-align: center; text-decoration: none !important; font-size: 1rem; line-height: 1.25rem; font-weight: 700; min-height: 2.55rem; box-sizing: border-box; }
    .dashboard-add-link * { color: #fff !important; }
    .dashboard-add-link:hover { background: var(--orange-dark); }
    .dashboard-green h2 { color: #fffaf2 !important; margin-top: .5rem; }
    .dose-alert { display: flex; align-items: center; gap: .7rem; background: #fffaf4; color: var(--brown); padding: .75rem; margin: .65rem 0; border-radius: 8px; }
    .dose-alert strong { display: block; font-family: Georgia, 'Times New Roman', serif; font-size: 1.08rem; }
    .dose-alert span { color: var(--muted-brown); font-size: .85rem; }
    .dose-dot { width: .9rem; height: .9rem; border-radius: 50%; background: #5aa24f; flex: 0 0 .9rem; }
    .dose-dot.yellow { background: #ecb525; }
    .dose-dot.red { background: #c83a2e; }
    .medication-image-wrap { width: 2in; margin: .75rem auto; text-align: center; }
    .medication-image-wrap img { display: block; width: 2in; height: 2in; object-fit: contain; background: #ffffff; border-radius: 6px; }
    .medication-image-caption { color: var(--muted-brown); font-size: .75rem; margin-top: .35rem; overflow-wrap: anywhere; }
    .medication-list-page { background: var(--paper); border: 1px solid var(--line); padding: 1.5rem; margin-top: 1rem; }
    .medication-list-page h2 { margin-top: 0; }
    .medication-list-meta { color: var(--muted-brown); margin-bottom: 1.2rem; }
    .print-medication-table { width: 100%; border-collapse: collapse; color: var(--brown); }
    .print-medication-table th { background: #405f4b; color: #fffaf2; text-align: left; font-weight: 700; padding: .7rem; }
    .print-medication-table td { border: 1px solid var(--line); padding: .7rem; vertical-align: top; background: #fffaf4; }
    .print-medication-table tr:nth-child(even) td { background: #f5eee5; }
    .print-medication-table strong { color: var(--brown); }
    .print-instructions { color: var(--muted-brown); font-size: .9rem; margin-top: 1rem; }
    @media print {
        [data-testid="stHeader"], [data-testid="stToolbar"], footer,
        .stButton, [data-testid="stFormSubmitButton"], .print-instructions,
        [data-testid="stDecoration"] { display: none !important; }
        .stApp, .main { background: #ffffff !important; }
        .block-container { max-width: none !important; padding: 0 !important; }
        .medication-list-page { border: 0; padding: 0; margin: 0; }
        .print-medication-table th { background: #405f4b !important; color: #ffffff !important; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
        .print-medication-table td { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
    }
    input[aria-label="Medication name"] { text-transform: uppercase; }
    .dosage-per-label { padding-top: 1.85rem; text-align: center; font-weight: 700; color: var(--muted-brown); }
    .stRadio div[role="radiogroup"] { display: grid !important; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .15rem .4rem; }
    .auth-card { max-width: 620px; margin: .5rem auto 1rem; background: transparent; border: 0; padding: 0; }
    .auth-card h1, .auth-card h2 { margin-top: 0; }
    .auth-image { width: 60%; margin: 0 auto .65rem; border: 0; border-radius: 10px; overflow: hidden; box-shadow: none; }
    .auth-image img { display: block; width: 100%; height: auto; }
    hr { border-color: var(--line); }
    </style>
    """,
    unsafe_allow_html=True,
)

if "auth_page" not in st.session_state:
    st.session_state.auth_page = "login"
if "show_login" not in st.session_state:
    st.session_state.show_login = False
if "is_authenticated" not in st.session_state:
    st.session_state.is_authenticated = False


def submit_name() -> None:
    name = st.session_state.name_input.strip()
    if name == "":
        st.session_state.name_warning = "Please enter your first name :)"
        return
    saved_name = find_account(name)
    if saved_name is None:
        st.session_state.name_warning = "No account found with that name. Please create an account first"
        return
    st.session_state.name_warning = ""
    st.session_state.user_name = saved_name
    st.session_state.is_new_user = False
    st.session_state.is_authenticated = True
    st.session_state.current_page = "dashboard"

def create_account() -> None:
    name = st.session_state.signup_name.strip()
    if name == "":
        st.session_state.signup_warning = "Please enter your first name :)"
    elif not create_user(name):
        st.session_state.signup_warning = "That name already has an account. Please go back and log in."
    else:
        st.session_state.signup_warning = ""
        st.session_state.user_name = name
        st.session_state.is_new_user = True
        st.session_state.is_authenticated = True
        st.session_state.current_page = "dashboard"

def go_back_to_welcome() -> None:
    st.session_state.show_login = False
    st.session_state.name_warning = ""
    st.session_state.name_input = ""

def render_login_page() -> None:
    st.markdown('<div class="auth-card">', unsafe_allow_html=True)
    if LOGIN_IMAGE_FILE.exists():
        encoded_login_image = base64.b64encode(LOGIN_IMAGE_FILE.read_bytes()).decode("ascii")
        image_mime_type = mimetypes.guess_type(LOGIN_IMAGE_FILE.name)[0] or "image/jpeg"
        st.markdown(
            f'''<div class="auth-image">
                <img src="data:{image_mime_type};base64,{encoded_login_image}" alt="Prescription Pilot medication management illustration">
            </div>''',
            unsafe_allow_html=True,
        )
    st.title("Prescription Pilot")
    st.subheader("Login")

    if not st.session_state.show_login:
        if st.button("Log in", key="login_button", type="primary", use_container_width=True):
            st.session_state.show_login = True
            st.session_state.name_warning = ""
            st.rerun()
    else:
        with st.form("login_form"):
            st.text_input("Enter First Name", key="name_input")
            if st.form_submit_button("Log in", type="primary", use_container_width=True):
                submit_name()
                if st.session_state.is_authenticated:
                    st.rerun()
        warning_slot = st.empty()
        if st.session_state.get("name_warning"):
            warning_slot.warning(st.session_state.name_warning)
        st.button("‹ Back", key="login_back_button", on_click=go_back_to_welcome, use_container_width=True)

    if st.button("Create Account", key="create_account_button", use_container_width=True):
        st.session_state.auth_page = "signup"
        st.session_state.show_login = False
        st.rerun()
    st.markdown('</div>', unsafe_allow_html=True)


def render_signup_page() -> None:
    st.markdown('<div class="auth-card">', unsafe_allow_html=True)
    st.title("Create Account")
    st.text_input("Sign up with your first name", key="signup_name", on_change=create_account)
    if st.session_state.get("signup_warning"):
        st.warning(st.session_state.signup_warning)

    if st.button("Back to login", key="back_to_login_button", use_container_width=True):
        st.session_state.show_login = False
        st.session_state.auth_page = "login"
        st.rerun()
    st.markdown('</div>', unsafe_allow_html=True)


if not st.session_state.is_authenticated:
    if st.session_state.auth_page == "signup":
        render_signup_page()
    else:
        render_login_page()
    st.stop()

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
elif st.query_params.get("page") in {"dashboard", "add", "medication_list"}:
    st.session_state.current_page = st.query_params["page"]
    st.query_params.clear()

def log_out() -> None:
    st.session_state.clear()


def render_account_bar() -> None:
    bar_left, bar_right = st.columns([4, 1])
    with bar_left:
        st.markdown(
            f'<div class="section-label">Signed in as {escape(str(st.session_state.user_name))}</div>',
            unsafe_allow_html=True,
        )
    with bar_right:
        st.button("Log out", key="logout_button", on_click=log_out, use_container_width=True)

@st.fragment(run_every="15s")
def render_dashboard_page() -> None:
    products = load_fda_products()
    dashboard_user_name = escape(str(st.session_state.get("user_name", "")).strip() or "User")
    st.markdown('<div class="section-label">User dashboard</div>', unsafe_allow_html=True)
    heading, add_action, list_action, interactions_action, drug_map_action = st.columns([3, 1, 1, 1, 1], gap="small")
    with heading:
        st.markdown("### Your medications at a glance")
    with add_action:
        if st.button("Add a medication", key="dashboard_add_medication", type="primary", use_container_width=True):
            st.session_state.current_page = "add"
            st.rerun()
    with list_action:
        if st.button("Medication List", key="dashboard_medication_list", type="primary", use_container_width=True):
            st.session_state.current_page = "medication_list"
            st.rerun()
    with interactions_action:
        if st.button(
            "Medication Interactions",
            key="dashboard_medication_interactions",
            type="primary",
            use_container_width=True,
        ):
            st.session_state.current_page = "interactions"
            st.rerun()
    with drug_map_action:
        if st.button(
            "Side Effect Map",
            key="dashboard_drug_map",
            type="primary",
            use_container_width=True,
        ):
            st.session_state.current_page = "drug_map"
            st.rerun()
            
    dashboard_left, dashboard_right = st.columns([1, 1], gap="medium")
    now = datetime.now()
    with dashboard_left:
        with st.container(key="dashboard-medication-list"):
            st.markdown('<div class="dashboard-kicker">Medication list for</div>', unsafe_allow_html=True)
            st.markdown(f'<div class="dashboard-name">Medication Profile for {dashboard_user_name}</div>', unsafe_allow_html=True)
            st.markdown('<div class="dashboard-list-hint">Tap a row for its profile ›</div>', unsafe_allow_html=True)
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
                with st.container(key=f"medication-row-{marker}-{index}"):
                    if st.button(
                        f"**{name}**  \n{marker_message}",
                        key=f"medication_profile_{index}",
                        use_container_width=True,
                    ):
                        st.session_state.selected_medication_index = index
                        st.session_state.current_page = "profile"
                        st.rerun()

    with dashboard_right:
        st.markdown('<div class="dashboard-green"><div class="dashboard-kicker">Notification when a dose is due</div><h2>Time to take your medication</h2>', unsafe_allow_html=True)
        due_medications = []
        seen_names = set()
        for index, name in enumerate(st.session_state.medication_names):
            if name in seen_names:
                continue
            seen_names.add(name)
            record = st.session_state.medication_profile.iloc[index]
            if not recurrence_matches_current_day(str(record["Frequency"]), now):
                continue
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
            reminder_times = medication_reminder_times(name)
            for reminder_index, reminder_time in enumerate(reminder_times):
                snooze_key = f"{name}_{reminder_index}"
                action_state = st.session_state.reminder_actions.get(name, {}).get(
                    reminder_index, {"status": "active", "until": None}
                )
                occurrence_key = now.date().isoformat()
                if action_state.get("occurrence") != occurrence_key:
                    action_state = {
                        "status": "active",
                        "until": None,
                        "occurrence": occurrence_key,
                    }
                    st.session_state.reminder_actions[name][reminder_index] = action_state
                snooze_until = action_state.get("until")
                if action_state.get("status") == "taken":
                    continue
                reminder_due_at = datetime.combine(now.date(), reminder_time)
                if now < reminder_due_at:
                    continue
                if st.session_state.snooze_open.get(snooze_key, False):
                    # Keep the notification visible so the user can choose a snooze duration
                    # even if the exact reminder minute has passed.
                    due_medications.append((name, reminder_time, reminder_index, False, marker))
                    continue
                if action_state.get("status") == "snoozed" and snooze_until and now < snooze_until:
                    continue
                # Once due, keep showing the notification until it is taken or snoozed.
                due_medications.append(
                    (
                        name,
                        reminder_time,
                        reminder_index,
                        action_state.get("status") == "snoozed",
                        marker,
                    )
                )

        if not due_medications:
            if st.session_state.medication_names:
                empty_message = "No medications are due right now."
            else:
                empty_message = "Your dose notifications will appear here after you add a medication."
            st.markdown(f'<p style="color:#3e2b25;">{empty_message}</p>', unsafe_allow_html=True)

        for name, reminder_time, reminder_index, snooze_expired, marker in due_medications:
            reminder_label = REMINDER_LABELS[reminder_index]
            if snooze_expired:
                alert_text = f"Snooze ended · {reminder_label} · {reminder_time.strftime('%I:%M %p')}"
            else:
                alert_text = f"Due now · {reminder_label} · {reminder_time.strftime('%I:%M %p')}"
            dose_row = st.columns([1.65, 0.8, 0.8])
            with dose_row[0]:
                st.markdown(f'<div class="dose-alert" style="margin:0;"><div class="dose-dot {marker}"></div><div><strong>{escape(name)}</strong><span>{escape(alert_text)}</span></div></div>', unsafe_allow_html=True)
            with dose_row[1]:
                if st.button("Took It", key=f"dashboard_took_{name}_{reminder_index}", use_container_width=True):
                    st.session_state.reminder_actions[name][reminder_index] = {
                        "status": "taken",
                        "until": None,
                        "occurrence": now.date().isoformat(),
                    }
                    st.session_state.snooze_open[f"{name}_{reminder_index}"] = False
                    st.rerun()
            with dose_row[2]:
                snooze_key = f"{name}_{reminder_index}"
                if not st.session_state.snooze_open.get(snooze_key, False):
                    if st.button("Snooze", key=f"dashboard_snooze_{name}_{reminder_index}", use_container_width=True):
                        st.session_state.snooze_open[snooze_key] = True
                        st.rerun()
                else:
                    # Show each duration immediately as its own horizontal row.
                    for snooze_minutes, snooze_label in (
                        (5, "5 minutes"),
                        (10, "10 minutes"),
                        (20, "20 minutes"),
                        (30, "30 minutes"),
                        (60, "1 hour"),
                    ):
                        if st.button(
                            snooze_label,
                            key=f"dashboard_snooze_option_{name}_{reminder_index}_{snooze_minutes}",
                            use_container_width=True,
                        ):
                            st.session_state.reminder_actions[name][reminder_index] = {
                                "status": "snoozed",
                                "until": datetime.now() + timedelta(minutes=snooze_minutes),
                                "occurrence": now.date().isoformat(),
                            }
                            st.session_state.snooze_open[snooze_key] = False
                            st.rerun()
        st.markdown('<p style="color:#3e2b25; margin-top:1rem;">Tapping “Took it” clears that medication’s dose alert.</p></div>', unsafe_allow_html=True)

def render_medication_list_page() -> None:
    """Render a print-friendly medication reconciliation list."""
    heading, action = st.columns([3, 1])
    with heading:
        st.markdown('<div class="section-label">Medication list</div>', unsafe_allow_html=True)
        st.markdown("### Medication list for doctor review")
    with action:
        if st.button("‹ Return to user dashboard", key="medication_list_back", type="primary", use_container_width=True):
            st.session_state.current_page = "dashboard"
            st.rerun()

    medication_rows = []
    for index, name in enumerate(st.session_state.medication_names):
        record = st.session_state.medication_profile.iloc[index]
        directions_text = escape(str(record["Route"]))
        frequency_text = escape(str(record["Frequency"]))
        medication_rows.append(
            "<tr>"
            f"<td><strong>{escape(str(name))}</strong></td>"
            f"<td>{escape(str(record['Medication Type']))}</td>"
            f"<td>{escape(str(record['Dosage']))}</td>"
            f"<td><strong>Directions:</strong> {directions_text}<br><strong>Frequency:</strong> {frequency_text}</td>"
            "</tr>"
        )

    generated_on = datetime.now().strftime("%B %d, %Y at %H:%M")
    if medication_rows:
        table_html = (
            '<table class="print-medication-table">'
            '<thead><tr><th>Medication</th><th>Type</th><th>Dosage</th><th>Directions and frequency</th></tr></thead>'
            '<tbody>' + "".join(medication_rows) + '</tbody></table>'
        )
    else:
        table_html = '<p>No medications have been added yet.</p>'

    st.markdown(
        f'''<div class="medication-list-page">
            <h2>Medication reconciliation list</h2>
            <div class="medication-list-meta">Prepared on {escape(generated_on)} · Bring this list to your healthcare provider.</div>
            {table_html}
            <div class="print-instructions">Use your browser’s Print command or press Ctrl+P (Windows) / Command+P (Mac) to print this page.</div>
        </div>''',
        unsafe_allow_html=True,
    )


def render_add_medication_page() -> None:
    st.markdown('<div class="section-label">Medication input</div>', unsafe_allow_html=True)
    st.markdown("### Enter your medication details")
    if st.button("‹ Back to dashboard"):
        st.session_state.current_page = "dashboard"
        st.rerun()
    medication_name = st.text_input("Medication name", placeholder="Generic or brand name, such as ibuprofen or Advil", key="add_medication_name")
    medication_type = st.selectbox("Medication Type", ["Prescription", "Over the counter"], key="add_medication_type")
    dosage_number_col, dosage_unit_col, dosage_per_col, dosage_form_col = st.columns([1, 1, 0.35, 1.5], gap="small")
    with dosage_number_col:
        dosage_number = st.text_input("Dose number", placeholder="10", key="add_dosage_number")
    with dosage_unit_col:
        dosage_unit = st.text_input("Dosage unit", placeholder="mg", key="add_dosage_unit")
    with dosage_per_col:
        st.markdown('<div class="dosage-per-label">per</div>', unsafe_allow_html=True)
    with dosage_form_col:
        dosage_form = st.text_input("Dose per tablet, capsule, puff, etc.", placeholder="tablet", key="add_dosage_form")
    dosage = build_dosage(dosage_number, dosage_unit, dosage_form)
    st.markdown("#### Directions")
    how_many_col, direction_unit_col, route_col = st.columns(3, gap="small")
    with how_many_col:
        directions_how_many = st.text_input("How many", placeholder="1", key="add_directions_how_many")
    with direction_unit_col:
        directions_unit = st.text_input("Unit (ex. tablet, capsule, teaspoon, etc.)", placeholder="tablet", key="add_directions_unit")
    with route_col:
        directions_route = st.selectbox(
            "Route",
            ["By mouth", "Topical", "Inhaled", "Injection", "Eye", "Ear", "Nasal", "Other"],
            key="add_directions_route",
        )
    st.markdown("**Frequency**")
    how_often_col, recurrence_col, day_col, day_month_col = st.columns(4, gap="small")
    with how_often_col:
        directions_how_often = st.selectbox("How often", HOW_OFTEN_OPTIONS, key="add_directions_how_often")
    with recurrence_col:
        directions_recurrence = st.selectbox("Recurrence", RECURRENCE_OPTIONS, key="add_directions_recurrence")
    day_of_week_disabled, day_of_month_disabled = recurrence_field_disabled_states(directions_recurrence)
    with day_col:
        directions_day = st.radio(
            "Days of the week",
            DAY_OF_WEEK_OPTIONS,
            index=0,
            key="add_day_of_week",
            disabled=day_of_week_disabled,
        )
    with day_month_col:
            directions_day_of_month = st.selectbox(
            "Day of the month",
                DAY_OF_MONTH_OPTIONS,
                format_func=lambda value: " " if value == "" else value,
                index=0,
            key="add_day_of_month",
            disabled=day_of_month_disabled,
        )
    route = f"{directions_how_many.strip()} {directions_unit.strip()} · {directions_route}".strip()
    frequency = build_frequency_direction(directions_how_often, directions_recurrence, directions_day, directions_day_of_month)
    time_slots, reminder_times, reminder_error = render_reminder_blocks("add_reminder")
    st.caption("Only enter the time you need to take this medication.")
    uploaded_image = st.file_uploader("Optional: Clear picture of the pill, liquid bottle, or inhaler", type=["png", "jpg", "jpeg", "webp"], key="add_medication_image")
    submitted = st.button("Save medication", type="primary", use_container_width=True)
    if submitted:
        missing = []
        if not medication_name.strip(): missing.append("medication name")
        if not dosage_number.strip(): missing.append("dose number")
        if not dosage_unit.strip(): missing.append("dosage unit")
        if not dosage_form.strip(): missing.append("dose per tablet, capsule, puff, etc.")
        if not directions_how_many.strip(): missing.append("how many")
        if not directions_unit.strip(): missing.append("directions unit")
        if not directions_how_often.strip(): missing.append("how often")
        if reminder_error: missing.append(reminder_error)
        add_medication(medication_name.strip().upper(), medication_type, dosage.strip(), route, frequency.strip(), reminder_times, uploaded_image.name if uploaded_image else None, uploaded_image.getvalue() if uploaded_image else None, time_slots=time_slots)
        if missing:
            st.error("Please provide: " + ", ".join(missing) + ".")
        else:
            add_medication(medication_name.strip().upper(), medication_type, dosage.strip(), route, frequency.strip(), reminder_times, uploaded_image.name if uploaded_image else None, uploaded_image.getvalue() if uploaded_image else None, time_slots=time_slots)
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
    current_dosage_number, current_dosage_unit, current_dosage_form = dosage_components(str(record["Dosage"]))
    current_how_many, current_directions_unit, current_route = split_route_direction(str(record["Route"]))
    current_how_often, current_recurrence, current_day, current_day_of_month = split_frequency_direction(current_frequency)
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

    medication_name = st.text_input("Medication name", value=old_name, key=f"edit_medication_name_{index}")
    medication_type_options = ["Prescription", "Over the counter"]
    medication_type = st.selectbox(
        "Medication Type",
        medication_type_options,
        index=medication_type_options.index(str(record["Medication Type"])) if str(record["Medication Type"]) in medication_type_options else 0,
        key=f"edit_medication_type_{index}",
    )
    dosage_number_col, dosage_unit_col, dosage_per_col, dosage_form_col = st.columns([1, 1, 0.35, 1.5], gap="small")
    with dosage_number_col:
        dosage_number = st.text_input("Dose number", value=current_dosage_number, key=f"edit_dosage_number_{index}")
    with dosage_unit_col:
        dosage_unit = st.text_input("Dosage unit", value=current_dosage_unit, key=f"edit_dosage_unit_{index}")
    with dosage_per_col:
        st.markdown('<div class="dosage-per-label">per</div>', unsafe_allow_html=True)
    with dosage_form_col:
        dosage_form = st.text_input("Dose per tablet, capsule, puff, etc.", value=current_dosage_form, key=f"edit_dosage_form_{index}")
    dosage = build_dosage(dosage_number, dosage_unit, dosage_form)
    st.markdown("#### Directions")
    how_many_col, direction_unit_col, route_col = st.columns(3, gap="small")
    with how_many_col:
        directions_how_many = st.text_input("How many", value=current_how_many, key=f"edit_directions_how_many_{index}")
    with direction_unit_col:
        directions_unit = st.text_input("Unit (ex. tablet, capsule, teaspoon, etc.)", value=current_directions_unit, key=f"edit_directions_unit_{index}")
    with route_col:
        route_options = ["By mouth", "Topical", "Inhaled", "Injection", "Eye", "Ear", "Nasal", "Other"]
        directions_route = st.selectbox(
            "Route",
            route_options,
            index=route_options.index(current_route) if current_route in route_options else 0,
            key=f"edit_directions_route_{index}",
        )
    st.markdown("**Frequency**")
    how_often_col, recurrence_col, day_col, day_month_col = st.columns(4, gap="small")
    with how_often_col:
        how_often_index = next(
            (option_index for option_index, option in enumerate(HOW_OFTEN_OPTIONS)
             if option.casefold() == current_how_often.casefold()),
            0,
        )
        directions_how_often = st.selectbox("How often", HOW_OFTEN_OPTIONS, index=how_often_index, key=f"edit_directions_how_often_{index}")
    with recurrence_col:
        recurrence_index = next(
            (option_index for option_index, option in enumerate(RECURRENCE_OPTIONS)
             if option.casefold() == current_recurrence.casefold()),
            0,
        )
        directions_recurrence = st.selectbox("Recurrence", RECURRENCE_OPTIONS, index=recurrence_index, key=f"edit_directions_recurrence_{index}")
    day_of_week_disabled, day_of_month_disabled = recurrence_field_disabled_states(directions_recurrence)
    with day_col:
        day_index = DAY_OF_WEEK_OPTIONS.index(current_day) if current_day in DAY_OF_WEEK_OPTIONS else 0
        directions_day = st.radio("Days of the week", DAY_OF_WEEK_OPTIONS, index=day_index, key=f"edit_day_of_week_{index}", disabled=day_of_week_disabled)
    with day_month_col:
            day_of_month_index = DAY_OF_MONTH_OPTIONS.index(current_day_of_month) if current_day_of_month in DAY_OF_MONTH_OPTIONS else 0
            directions_day_of_month = st.selectbox(
                "Day of the month",
                DAY_OF_MONTH_OPTIONS,
                format_func=lambda value: " " if value == "" else value,
                index=day_of_month_index,
                key=f"edit_day_of_month_{index}",
                disabled=day_of_month_disabled,
            )
    route = f"{directions_how_many.strip()} {directions_unit.strip()} · {directions_route}".strip()
    frequency = build_frequency_direction(directions_how_often, directions_recurrence, directions_day, directions_day_of_month)
    edit_slots = current_slots if all(slot in REMINDER_LABELS for slot in current_slots) else ["Reminder 1"]
    time_slots, reminder_times, reminder_error = render_reminder_blocks(
        f"edit_reminder_{index}",
        current_slot=edit_slots,
        current_time=current_reminders,
    )
    st.caption("Only enter the time you need to take this medication.")
    uploaded_image = st.file_uploader("Replace medication image (optional)", type=["png", "jpg", "jpeg", "webp"], key=f"edit_medication_image_{index}")
    submitted = st.button("Save changes", type="primary", use_container_width=True)

    if submitted:
        missing = []
        if not medication_name.strip(): missing.append("medication name")
        if not dosage_number.strip(): missing.append("dose number")
        if not dosage_unit.strip(): missing.append("dosage unit")
        if not dosage_form.strip(): missing.append("dose per tablet, capsule, puff, etc.")
        if not directions_how_many.strip(): missing.append("how many")
        if not directions_unit.strip(): missing.append("directions unit")
        if not directions_how_often.strip(): missing.append("how often")
        if reminder_error: missing.append(reminder_error)
        if missing:
            st.error("Please provide: " + ", ".join(missing) + ".")
        else:
            update_medication(
                index,
                old_name,
                medication_name.strip().upper(),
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

def render_medication_interactions_page():
    """
    Displays the DailyMed medication interaction search page
    """
    med_data = load_medication_interactions() # load DailyMed dataset
    st.markdown('<div class="section-label">Medication Safety</div>', unsafe_allow_html=True)
    st.markdown("### Medication Interactions")
    st.write('Search for a prescription medication using its brand or generic name to view its potential drug interactions.')
    if med_data.empty:
        st.error("The medication interaction dataset could not be loaded")
        return
    # option 1: select a medication already saved to the dashboard
    user_medications = st.session_state.get('medication_names', []) # get medications already saved to the user's dashboard

    if user_medications:
        selected_medication = st.selectbox('Select a medication from your profile:', user_medications)
        if st.button('Check Interactions'):
            results = search_medication(selected_medication, med_data)
            medication_info = display_medication_info(results)
            if not medication_info.empty:
                st.subheader('Medication Search Results')
                for i, medication in medication_info.iterrows():
                    st.write('**Brand Name:**', medication['brand_names'])
                    st.write('**Generic Name:**', medication['generic_names'])
                    st.write('**Active Ingredients:**', medication['active_ingredients'])

                    with st.expander('Potential Drug Interactions'):
                        st.write(medication['drug_interactions'])
                    st.divider() # handles scenarios with multiple matching medication records
            else:
                st.warning('Interaction information is unavailable for the medication entered in the current DailyMed dataset.') # This is if the given input has no information in the associated data
    else:
        st.info('You have not added any medications to your profile yet.')
    st.divider()
        
    # option 2: manually search for any medication
    st.markdown('### Search Another Medication')
    with st.form(key="medication_search_form"):
        search_term = st.text_input(
            "Enter medication name:",
            placeholder="Search by brand or generic name"
        )
        search_button = st.form_submit_button("Search")
    # Process medication search
    if search_button:
        if search_term.strip():
            results = search_medication(search_term, med_data)
            medication_info = display_medication_info(results)
            if not medication_info.empty:
                st.subheader('Medication Search Results')
                for i, medication in medication_info.iterrows():
                    st.write('**Brand Name:**', medication['brand_names'])
                    st.write('**Generic Name:**', medication['generic_names'])
                    st.write('**Active Ingredients:**', medication['active_ingredients'])

                    with st.expander('Potential Drug Interactions'):
                        st.write(medication['drug_interactions'])
                    st.divider() # handles scenarios with multiple matching medication records
            else:
                st.warning('Medication information is unavailable for the medication entered.')
        else:
            st.warning('Please enter a medication name.')
            
    # Disclaimer 
    st.caption(
        'DISCLAIMER: All drug interaction information comes from DailyMed prescribing labels and is intended '
        'for basic informational uses only. It should not replace professional medical advice.'
    )
    # Data source info
    st.write('Data Source: [DailyMed](https://www.dailymed.nlm.nih.gov/dailymed/about-dailymed.cfm)')

    # return to dashboard
    if st.button("Return to Dashboard", key="interactions_return"):
        st.session_state.current_page = "dashboard"
        st.rerun()

    
# --- Side effect similarity map ---------------------------------------------------
# Reads data/my_drug_map.csv (columns: drug, x, y, effects), which the analysis notebook exports.
# x and y are the notebook's SMACOF positions; similarity is shared side effects / all side effects
# either medication lists. The page is drawn by the HTML/JavaScript in DRUG_MAP_TEMPLATE below.
DRUG_MAP_MAX_COLORS = 8  # distinct colors in the palette; extra groups are not allowed


def effect_set(value) -> frozenset:
    """Read one 'effects' cell: a set/list, 'a | b | c', or the text of a frozenset like "frozenset({'a'})"."""
    if isinstance(value, (set, frozenset, list, tuple, np.ndarray)):
        return frozenset(str(item).strip() for item in value if str(item).strip())
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return frozenset()
    text = str(value).strip()
    wrapped = re.match(r"^(?:frozen)?set\((.*)\)$", text, re.S)
    if wrapped:
        text = wrapped.group(1).strip()
    if text[:1] in "{[(":
        try:
            return frozenset(str(item).strip() for item in ast.literal_eval(text) if str(item).strip())
        except (ValueError, SyntaxError):
            pass
    return frozenset(item.strip() for item in text.split("|") if item.strip())


def average_linkage_groups(distance: np.ndarray, group_count: int) -> np.ndarray:
    """Merge the two closest groups until group_count remain (average linkage). Returns a group id per row."""
    count = len(distance)
    work = np.array(distance, dtype=float)
    np.fill_diagonal(work, np.inf)
    size, alive, members = np.ones(count), np.ones(count, bool), {i: [i] for i in range(count)}
    for _ in range(count - group_count):
        masked = np.where(alive[:, None] & alive[None, :], work, np.inf)
        a, b = divmod(int(np.argmin(masked)), count)
        merged = (size[a] * work[a] + size[b] * work[b]) / (size[a] + size[b])
        work[a, :], work[:, a] = merged, merged
        work[a, a] = np.inf
        work[b, :], work[:, b] = np.inf, np.inf
        alive[b] = False
        size[a] += size[b]
        members[a] += members.pop(b)
    labels = np.zeros(count, dtype=int)
    for group, rows in enumerate(members.values()):
        labels[rows] = group
    return labels


def build_drug_map_html(data, clusters: int = 6) -> str:
    """Return the interactive map as one HTML string.

    data     : path to the map CSV, or the notebook's map_data DataFrame
               (drug name in a column called drug/ingredient/name, or in the index)
    clusters : number of color groups (2 to 8)
    """
    df = pd.read_csv(data) if isinstance(data, (str, Path)) else data.copy()
    if "drug" not in df.columns:
        for alternative in ("ingredient", "name"):
            if alternative in df.columns:
                df = df.rename(columns={alternative: "drug"})
                break
        else:
            df = df.reset_index().rename(columns={df.index.name or "index": "drug"})
    missing = {"drug", "x", "y", "effects"} - set(df.columns)
    if missing:
        raise ValueError(f"The map file needs columns drug, x, y, effects. Missing: {sorted(missing)}")
    df = df.dropna(subset=["drug", "x", "y"]).reset_index(drop=True)
    sets = [effect_set(cell) for cell in df["effects"]]
    keep = [i for i, effects in enumerate(sets) if effects]
    df, sets = df.iloc[keep].reset_index(drop=True), [sets[i] for i in keep]
    n = len(df)
    if n < 3:
        raise ValueError("Need at least 3 drugs with side effects to build a map.")

    # Similarity: shared side effects / all side effects either drug lists.
    vocab = sorted(set().union(*sets))
    column = {term: j for j, term in enumerate(vocab)}
    has = np.zeros((n, len(vocab)))
    for i, effects in enumerate(sets):
        for term in effects:
            has[i, column[term]] = 1
    shared = has @ has.T
    either = has.sum(1)[:, None] + has.sum(1)[None, :] - shared
    similarity = shared / either

    # Color groups: drugs whose side effect lists overlap most.
    group_count = max(2, min(clusters, DRUG_MAP_MAX_COLORS, n // 4))
    distance = 1 - similarity
    np.fill_diagonal(distance, 0)
    raw_groups = average_linkage_groups(distance, group_count)
    order = sorted(set(raw_groups), key=lambda g: -(raw_groups == g).sum())  # biggest group first
    group_of = np.array([order.index(g) for g in raw_groups])
    overall = has.mean(0)
    groups = []
    for g in range(len(order)):
        rows = np.where(group_of == g)[0]
        frequency = has[rows].mean(0)
        ranked = [j for j in np.argsort(-(frequency - overall)) if frequency[j] >= 0.3] or list(np.argsort(-frequency))
        terms = [vocab[j] for j in ranked[:3]]
        groups.append({"label": ", ".join(terms), "short": " & ".join(terms[:2]), "n": int(len(rows))})

    # Positions: the notebook's own, scaled evenly in x and y so distances stay true.
    xy = df[["x", "y"]].to_numpy(float)
    xy = xy - xy.min(0)
    xy = xy / (xy.max() if xy.max() > 0 else 1.0)
    dims = {"xs": round(float(xy[:, 0].max()), 4) or 1.0, "ys": round(float(xy[:, 1].max()), 4) or 1.0}
    spots = [tuple(np.round(p, 5)) for p in xy]
    for spot in set(spots):  # identical lists share a spot: fan them out so each dot can be hovered
        same = [i for i, other in enumerate(spots) if other == spot]
        if len(same) > 1:
            for turn, i in enumerate(same):
                angle = 2 * np.pi * turn / len(same)
                xy[i] += 0.014 * np.array([np.cos(angle), np.sin(angle)])

    # Axis labels: the side effects that line up most with each direction.
    def axis_end(axis: int, sign: int) -> str:
        offset = xy[:, axis] - xy[:, axis].mean()
        scored = []
        for j in range(len(vocab)):
            if 3 <= has[:, j].sum() <= n - 3:
                scored.append((sign * np.corrcoef(has[:, j], offset)[0, 1], vocab[j]))
        scored.sort(reverse=True)
        return ", ".join(term for score, term in scored[:3] if score > 0.1)

    axes = {"x": {"lo": axis_end(0, -1), "hi": axis_end(0, 1)}, "y": {"lo": axis_end(1, -1), "hi": axis_end(1, 1)}}

    # One record per drug for the page.
    names = [str(name).strip() for name in df["drug"]]
    pretty = [name[:1].upper() + name[1:] for name in names]
    points = []
    for i in range(n):
        twins = [j for j in range(n) if j != i and sets[j] == sets[i]]
        closest = [j for j in np.argsort(-similarity[i]) if j != i and sets[j] != sets[i] and similarity[i, j] > 0][:3]
        points.append({
            "n": pretty[i], "x": round(float(xy[i, 0]), 4), "v": round(float(xy[i, 1]), 4),
            "c": int(group_of[i]), "ef": sorted(sets[i]),
            "tw": [pretty[j] for j in twins[:5]] + (["+%d more" % (len(twins) - 5)] if len(twins) > 5 else []),
            "nb": [[int(j), round(float(similarity[i, j]), 2), sorted(sets[i] & sets[j]), int(shared[i, j]), int(either[i, j])]
                   for j in closest],
        })
    payload = {"points": points, "groups": groups, "axes": axes, "dims": dims}
    return DRUG_MAP_TEMPLATE.replace("__DATA__", json.dumps(payload, separators=(",", ":")).replace("</", "<\\/"))


DRUG_MAP_TEMPLATE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Drug similarity</title>
<style>
:root{--font:system-ui,-apple-system,"Segoe UI",sans-serif;
 --surface:#fffdf8;--ink:#3e2b25;--ink2:#78675d;--hair:#e6d7c5;--wash:rgba(62,43,37,.06);--accent:#a9482b;
 --s1:#257de0;--s2:#f47230;--s3:#00b894;--s4:#f2a600;--s5:#ee7fac;--s6:#008a17;--s7:#6a4ce2;--s8:#ec4647;--other:#9a9a9a;
 --shadow:0 8px 28px rgba(62,43,37,.18)}
*{box-sizing:border-box}
html,body{height:100%;margin:0}
body{background:var(--surface);color:var(--ink);font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;display:flex;flex-direction:column}
button,input{font:inherit;color:inherit}
body{font-family:var(--font)}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
header{display:flex;align-items:center;gap:16px;padding:14px 22px 8px;flex-wrap:wrap}
.search{position:relative;flex:0 1 300px}
.search input{width:100%;height:36px;padding:0 12px;border:1px solid var(--hair);border-radius:8px;background:var(--surface)}
.search input:focus{outline:2px solid color-mix(in srgb,var(--accent) 35%,transparent);border-color:var(--accent)}
#mc{position:absolute;right:34px;top:8px;color:var(--ink2);font-size:12.5px;pointer-events:none}
#stage{flex:1;min-height:0;display:flex;padding:0 22px 14px}
#plot{position:relative;flex:1;min-width:0}
canvas{position:absolute;inset:0;width:100%;height:100%;display:block;cursor:crosshair;touch-action:none}
canvas.pan{cursor:grab}canvas.drag{cursor:grabbing}canvas.hit{cursor:pointer}
#legend{flex:0 0 250px;padding:6px 0 0 14px;overflow:auto}
.lt{font-size:15px;margin:0 0 8px 8px}
.lg{display:flex;align-items:center;gap:10px;width:100%;text-align:left;border:0;background:none;padding:6px 8px;border-radius:8px;cursor:pointer}
.lg:hover{background:var(--wash)}
.lg[aria-pressed=true]{background:var(--wash);font-weight:600}
.lg .dot{width:14px;height:14px;border-radius:50%;flex:none;background:color-mix(in srgb,var(--c) 50%,transparent);border:1.5px solid var(--c)}
.lg .ct{margin-left:auto;color:var(--ink2);font-size:12.5px;font-weight:400}
.sw{width:10px;height:10px;border-radius:50%;flex:none;display:inline-block}
#tip{position:fixed;z-index:10;pointer-events:none;display:none;width:min(340px,calc(100vw - 16px));background:var(--surface);border:1px solid var(--hair);border-radius:12px;padding:12px 14px;box-shadow:var(--shadow)}
#tip .nm{font-weight:650;font-size:15px;line-height:1.3}
.sec{color:var(--ink2);font-size:12.5px}
.grp{display:flex;align-items:center;gap:8px;margin-top:6px;font-weight:550}
.lab{margin-top:12px;font-size:12.5px;color:var(--ink2)}
.tags{display:flex;flex-wrap:wrap;gap:4px;margin-top:5px}
.tag{border:1px solid var(--hair);border-radius:999px;padding:1px 9px;font-size:12.5px}
.simrow{padding-top:8px}
.l1{display:flex;align-items:center;gap:8px;font-weight:550}
.nn{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.l1 b{margin-left:auto;font-weight:600;font-variant-numeric:tabular-nums}
.l2{margin:2px 0 0 18px;color:var(--ink2);font-size:12.5px}
@media (max-width:760px){header,#stage{padding-left:14px;padding-right:14px}.search{flex-basis:100%}
 #stage{flex-direction:column-reverse}#legend{flex:none;max-height:34%;padding:8px 0 0}}
body{border:1px solid var(--hair)}
header{padding-top:8px}
</style></head><body>
<header>
 <div class="search"><input id="q" type="search" placeholder="Search a drug or side effect" autocomplete="off" aria-label="Search for a drug or side effect"><span id="mc"></span></div>
</header>
<main id="stage">
 <div id="plot"><canvas id="cv" tabindex="0" aria-label="Scatter plot of drugs. The closer two dots are, the more side effects the drugs share. Scroll to zoom, drag to pan."></canvas></div>
 <aside id="legend" aria-label="Filter by group"></aside>
</main>
<div id="tip" role="tooltip"></div>
<script>
const D=__DATA__,P=D.points,G=D.groups,AX=D.axes,DM=D.dims,N=P.length;
const $=id=>document.getElementById(id);
function h(tag,props,...kids){const e=document.createElement(tag);for(const k in props||{}){const v=props[k];if(k==='class')e.className=v;else if(k==='style')e.style.cssText=v;else if(k.startsWith('on'))e[k]=v;else e.setAttribute(k,v)}for(const c of kids.flat(Infinity)){if(c==null||c===false||c===0)continue;e.append(c.nodeType?c:document.createTextNode(String(c)))}return e}
const fill=(el,...kids)=>{el.replaceChildren(...kids.flat(Infinity).filter(c=>c!=null&&c!==false&&c!==0));return el};
const swv=k=>k<8?'var(--s'+(k+1)+')':'var(--other)';
const fmt=n=>n.toLocaleString();
const gOf=k=>G[Math.min(k,G.length-1)];
const gi=i=>Math.min(P[i].c,G.length-1);
const low=P.map(p=>(p.n+' '+p.ef.join(' ')).toLowerCase());
const cv=$('cv'),ctx=cv.getContext('2d');
let W=0,H=0,dpr=1,view={k:1,ox:0,oy:0},only=-1,matches=null,pin=-1,hov=-1,raf=0,anim=0;
const X=new Float32Array(N),Y=new Float32Array(N),C={s:[]};
const M={l:66,t:14,r:10,b:64};
const R=()=>({l:M.l,t:M.t,w:Math.max(60,W-M.l-M.r),h:Math.max(60,H-M.t-M.b)});
// the notebook's positions are drawn at equal scale in x and y, so distances stay true
function base(){const r=R(),sc=Math.min(r.w/DM.xs,r.h/DM.ys)*.9;return{r,sc,bx:(r.w-DM.xs*sc)/2,by:(r.h-DM.ys*sc)/2}}
const uOf=(p,B)=>B.bx+p.x*B.sc,wOf=(p,B)=>B.by+(DM.ys-p.v)*B.sc;
const vis=i=>only<0||gi(i)===only;
const shown=i=>vis(i)&&(!matches||matches.has(i));
let FONT='system-ui,sans-serif';
function readColors(){const cs=getComputedStyle(document.documentElement),g=n=>cs.getPropertyValue(n).trim();FONT=g('--font')||FONT;C.s=[1,2,3,4,5,6,7,8].map(i=>g('--s'+i));C.other=g('--other');C.surface=g('--surface');C.ink=g('--ink');C.ink2=g('--ink2')}
const col=k=>k<8?C.s[k]:C.other;

// ---- drawing ----------------------------------------------------------
function draw(){if(!raf)raf=requestAnimationFrame(render)}
function render(){raf=0;const B=base(),r=B.r,k=view.k;ctx.setTransform(dpr,0,0,dpr,0,0);ctx.fillStyle=C.surface;ctx.fillRect(0,0,W,H);
 const rad=Math.min(13,7.5+Math.log2(k)*1.6),K=G.length,bright=Array.from({length:K},()=>[]),dim=Array.from({length:K},()=>[]);
 for(let i=0;i<N;i++){const p=P[i];X[i]=r.l+uOf(p,B)*k+view.ox;Y[i]=r.t+wOf(p,B)*k+view.oy;if(!vis(i))continue;
  if(X[i]<r.l-14||X[i]>r.l+r.w+14||Y[i]<r.t-14||Y[i]>r.t+r.h+14)continue;(!matches||matches.has(i)?bright:dim)[gi(i)].push(i)}
 ctx.save();ctx.beginPath();ctx.rect(r.l,r.t,r.w,r.h);ctx.clip();
 const paint=(arr,fa,sa,rd)=>{for(let c=0;c<K;c++){const a=arr[c];if(!a.length)continue;ctx.beginPath();for(const i of a){ctx.moveTo(X[i]+rd,Y[i]);ctx.arc(X[i],Y[i],rd,0,6.2832)}
  ctx.globalAlpha=fa;ctx.fillStyle=col(c);ctx.fill();ctx.globalAlpha=sa;ctx.strokeStyle=col(c);ctx.lineWidth=1.2;ctx.stroke()}ctx.globalAlpha=1};
 paint(dim,.06,.14,rad*.85);paint(bright,.5,.95,rad);
 const f=pin>=0?pin:hov;
 if(f>=0&&shown(f)){ctx.strokeStyle=C.ink;ctx.lineWidth=1;ctx.globalAlpha=.35;for(const e of P[f].nb){ctx.beginPath();ctx.moveTo(X[f],Y[f]);ctx.lineTo(X[e[0]],Y[e[0]]);ctx.stroke()}
  ctx.globalAlpha=1;ctx.lineWidth=1.6;for(const e of P[f].nb){ctx.beginPath();ctx.arc(X[e[0]],Y[e[0]],rad+3,0,6.2832);ctx.stroke()}
  ctx.lineWidth=2.6;ctx.beginPath();ctx.arc(X[f],Y[f],rad+4,0,6.2832);ctx.stroke()}
 // drug names once there is room: zoomed in, one group isolated, or a short list of matches
 if(k>=2||only>=0||(matches&&matches.size<=30)){const boxes=[];ctx.font='12px '+FONT;ctx.textBaseline='middle';ctx.textAlign='left';ctx.lineJoin='round';
  for(const arr of bright)for(const i of arr){const t=P[i].n,w=ctx.measureText(t).width,x=X[i]+rad+4,y=Y[i],bx=[x-2,y-8,x+w+2,y+8];
   if(x<r.l||x+w>r.l+r.w||y<r.t||y>r.t+r.h)continue;let hit=false;for(const o of boxes)if(bx[0]<o[2]&&bx[2]>o[0]&&bx[1]<o[3]&&bx[3]>o[1]){hit=true;break}if(hit)continue;boxes.push(bx);
   ctx.lineWidth=3.5;ctx.strokeStyle=C.surface;ctx.strokeText(t,x,y);ctx.fillStyle=C.ink;ctx.fillText(t,x,y)}}
 ctx.restore();
 // axes: lines on the left and bottom only, like a classic scatter plot
 ctx.strokeStyle=C.ink;ctx.lineWidth=1.5;ctx.beginPath();ctx.moveTo(r.l,r.t);ctx.lineTo(r.l,r.t+r.h);ctx.lineTo(r.l+r.w,r.t+r.h);ctx.stroke();
 ctx.font='13px '+FONT;ctx.textBaseline='alphabetic';
 const clip=(t,w)=>{while(t.length>3&&ctx.measureText(t).width>w)t=t.slice(0,-2);return t};
 const half=r.w/2-10;ctx.fillStyle=C.ink2;ctx.textAlign='left';if(AX.x.lo)ctx.fillText(clip('← '+AX.x.lo,half),r.l,r.t+r.h+24);ctx.textAlign='right';if(AX.x.hi)ctx.fillText(clip(AX.x.hi+' →',half),r.l+r.w,r.t+r.h+24);
 ctx.fillStyle=C.ink;ctx.textAlign='center';ctx.fillText('Side-effect profile, axis 1',r.l+r.w/2,r.t+r.h+48);
 ctx.save();ctx.translate(r.l-14,r.t+r.h);ctx.rotate(-Math.PI/2);const hy=r.h/2-10;ctx.fillStyle=C.ink2;ctx.textAlign='left';if(AX.y.lo)ctx.fillText(clip('← '+AX.y.lo,hy),0,0);ctx.textAlign='right';if(AX.y.hi)ctx.fillText(clip(AX.y.hi+' →',hy),r.h,0);
 ctx.fillStyle=C.ink;ctx.textAlign='center';ctx.fillText('Side-effect profile, axis 2',r.h/2,-24);ctx.restore()}

// ---- view: zoom, pan, fit ---------------------------------------------
function goView(t){cancelAnimationFrame(anim);if(matchMedia('(prefers-reduced-motion:reduce)').matches){view=t;draw();return}
 const a={...view},t0=performance.now(),step=now=>{const u=Math.min(1,(now-t0)/260),e=1-Math.pow(1-u,3);view={k:a.k+(t.k-a.k)*e,ox:a.ox+(t.ox-a.ox)*e,oy:a.oy+(t.oy-a.oy)*e};draw();if(u<1)anim=requestAnimationFrame(step)};anim=requestAnimationFrame(step)}
function zoomAt(f,mx,my){const r=R(),nk=Math.max(1,Math.min(40,view.k*f));f=nk/view.k;if(nk===1){view={k:1,ox:0,oy:0}}else view={k:nk,ox:(mx-r.l)-(mx-r.l-view.ox)*f,oy:(my-r.t)-(my-r.t-view.oy)*f};draw()}
function fitShown(){const B=base(),r=B.r;let u0=1e9,u1=-1e9,v0=1e9,v1=-1e9,c=0;for(let i=0;i<N;i++){if(!shown(i))continue;c++;const u=uOf(P[i],B),w=wOf(P[i],B);u0=Math.min(u0,u);u1=Math.max(u1,u);v0=Math.min(v0,w);v1=Math.max(v1,w)}
 if(!c||(only<0&&!matches))return goView({k:1,ox:0,oy:0});
 const k=Math.max(1,Math.min(8,.78*r.w/Math.max(90,u1-u0),.78*r.h/Math.max(90,v1-v0)));goView({k,ox:r.w/2-(u0+u1)/2*k,oy:r.h/2-(v0+v1)/2*k})}
function nearest(mx,my){const r=R();if(mx<r.l||mx>r.l+r.w||my<r.t||my>r.t+r.h)return -1;let b=-1,bd=16*16;
 for(let i=0;i<N;i++){if(!shown(i))continue;const dx=X[i]-mx,dy=Y[i]-my,d=dx*dx+dy*dy;if(d<bd){bd=d;b=i}}return b}

// ---- hover card: which side effects this drug shares with its closest matches
const tags=a=>h('div',{class:'tags'},a.map(t=>h('span',{class:'tag'},t)));
function simRow(e){const[j,v,sh,ns,nu]=e;return h('div',{class:'simrow'},
 h('div',{class:'l1'},h('span',{class:'sw',style:'background:'+swv(P[j].c)}),h('span',{class:'nn'},P[j].n),h('b',null,Math.round(v*100)+'%')),
 h('div',{class:'l2'},ns+' of '+nu+' effects in common: '+sh.join(', ')))}
function tipBody(i){const p=P[i],ef=p.ef.length>10?p.ef.slice(0,10).concat('+'+(p.ef.length-10)+' more'):p.ef;return[
 h('div',{class:'nm'},p.n),h('div',{class:'grp'},h('span',{class:'sw',style:'background:'+swv(p.c)}),gOf(p.c).label),
 p.tw.length>0&&h('div',{class:'sec',style:'margin-top:6px'},'Same list as '+p.tw.join(', ')),
 h('div',{class:'lab'},'Lists '+p.ef.length+' side effects'),tags(ef),
 p.nb.length>0&&[h('div',{class:'lab'},'Most similar drugs'),p.nb.map(simRow)]]}
function place(x,y){const t=$('tip'),w=t.offsetWidth,hh=t.offsetHeight;t.style.left=Math.max(8,Math.min(x+16,innerWidth-w-8))+'px';t.style.top=Math.max(8,Math.min(y+16,innerHeight-hh-8))+'px'}
function show(i,x,y){const t=$('tip');fill(t,tipBody(i));t.style.display='block';place(x,y)}
function hide(){$('tip').style.display='none'}
function setPin(i,x,y){pin=i;show(i,x,y);draw()}
function clearPin(){if(pin>=0){pin=-1;hide();draw()}}

// ---- pointer ------------------------------------------------------------
const ptrs=new Map();let moved=0;
cv.addEventListener('pointerdown',e=>{cv.setPointerCapture(e.pointerId);ptrs.set(e.pointerId,{x:e.clientX,y:e.clientY});moved=0;cancelAnimationFrame(anim);if(view.k>1)cv.classList.add('drag')});
cv.addEventListener('pointermove',e=>{const b=cv.getBoundingClientRect(),mx=e.clientX-b.left,my=e.clientY-b.top,pp=ptrs.get(e.pointerId);
 if(pp){const dx=e.clientX-pp.x,dy=e.clientY-pp.y;
  if(ptrs.size===2){const o=[...ptrs.entries()].find(([id])=>id!==e.pointerId)[1],d0=Math.hypot(pp.x-o.x,pp.y-o.y),d1=Math.hypot(e.clientX-o.x,e.clientY-o.y);if(d0>0)zoomAt(d1/d0,(e.clientX+o.x)/2-b.left,(e.clientY+o.y)/2-b.top);moved=9}
  else{moved+=Math.abs(dx)+Math.abs(dy);if(moved>4&&view.k>1){view.ox+=dx;view.oy+=dy;hide();draw()}}
  pp.x=e.clientX;pp.y=e.clientY;return}
 if(pin>=0)return;const i=nearest(mx,my);cv.classList.toggle('hit',i>=0);
 if(i!==hov){hov=i;i>=0?show(i,e.clientX,e.clientY):hide();draw()}else if(i>=0)place(e.clientX,e.clientY)});
cv.addEventListener('pointerup',e=>{const was=ptrs.size;ptrs.delete(e.pointerId);cv.classList.remove('drag');
 if(was===1&&moved<=4){const b=cv.getBoundingClientRect(),i=nearest(e.clientX-b.left,e.clientY-b.top);i>=0?setPin(i,e.clientX,e.clientY):clearPin()}});
cv.addEventListener('pointercancel',e=>{ptrs.delete(e.pointerId);cv.classList.remove('drag')});
cv.addEventListener('pointerleave',()=>{if(pin<0&&!ptrs.size){hov=-1;hide();draw()}});
cv.addEventListener('wheel',e=>{e.preventDefault();clearPin();const b=cv.getBoundingClientRect();zoomAt(Math.exp(-e.deltaY*(e.ctrlKey?.01:.0016)),e.clientX-b.left,e.clientY-b.top);cv.classList.toggle('pan',view.k>1)},{passive:false});
cv.addEventListener('dblclick',()=>{clearPin();goView({k:1,ox:0,oy:0})});
addEventListener('keydown',e=>{if(e.key==='Escape')clearPin()});

// ---- legend (filter) -------------------------------------------------------
function renderLegend(){fill($('legend'),h('p',{class:'lt'},'Side-effect group'),G.map((g,k)=>h('button',{class:'lg','aria-pressed':String(only===k),title:g.label,style:'--c:'+swv(k),
 onclick:()=>{only=only===k?-1:k;clearPin();hov=-1;hide();renderLegend();fitShown();draw()}},h('span',{class:'dot'}),g.short||g.label,h('span',{class:'ct'},fmt(g.n)))))}

// ---- search: drug names and side effects ------------------------------------
const q=$('q');
q.oninput=()=>{const s=q.value.trim().toLowerCase();clearPin();hov=-1;hide();matches=null;if(s){matches=new Set();low.forEach((t,i)=>{if(t.includes(s))matches.add(i)})}
 $('mc').textContent=matches?fmt(matches.size)+(matches.size===1?' match':' matches'):'';fitShown();draw()};
q.onkeydown=e=>{if(e.key==='Escape'){q.value='';q.oninput()}
 else if(e.key==='Enter'&&matches&&matches.size){const f=[...matches].find(vis);if(f===undefined)return;const B=base(),r=B.r,k=Math.max(view.k,3);
  goView({k,ox:r.w/2-uOf(P[f],B)*k,oy:r.h/2-wOf(P[f],B)*k});setTimeout(()=>{const b=cv.getBoundingClientRect();pin=f;show(f,b.left+r.l+r.w/2,b.top+r.t+r.h/2);draw()},300)}};

// ---- sizing -----------------------------------------------------------------
function size(){dpr=window.devicePixelRatio||1;const b=$('plot').getBoundingClientRect();W=b.width;H=b.height;cv.width=Math.round(W*dpr);cv.height=Math.round(H*dpr);draw()}
let rt=0;addEventListener('resize',()=>{clearTimeout(rt);rt=setTimeout(()=>{clearPin();size()},100)});
readColors();renderLegend();size();
</script></body></html>
"""


@st.cache_data(show_spinner=False)
def load_drug_map_html(source: str, clusters: int = 6) -> str:
    """Build the side-effect similarity map from my_drug_map.csv."""
    return build_drug_map_html(source, clusters=clusters)


def render_drug_map_page() -> None:
    """Interactive map of which medications list similar side effects."""
    st.markdown('<div class="section-label">Medication Safety</div>', unsafe_allow_html=True)
    st.markdown("### Side Effect Similarity")
    st.write(
        "Each dot is a medication ingredient. The closer two dots are, the more side effects their prescribing "
        "labels list in common. Hover a dot to see which ones they share, or search by medication or side effect."
    )
    map_file = next((path for path in DRUG_MAP_SEARCH if path.exists()), None)
    if map_file is None:
        st.error(
            f"The side effect similarity data could not be loaded. Save the notebook's map as "
            f"{DRUG_MAP_FILE} (in your notebook: map_data.to_csv(\"data/my_drug_map.csv\"))."
        )
    else:
        try:
            components.html(load_drug_map_html(str(map_file), 6), height=760, scrolling=False)
        except Exception as error:  # a bad map file should not take down the app
            st.error(f"The side effect map could not be built: {error}")
    st.caption(
        "Only medications whose DailyMed label gives a complete list of recognized most-common side effects are "
        "included, so every comparison is based on full lists. Similarity is the number of shared side effects "
        "divided by all side effects either medication lists. This is for general information only and does not "
        "replace professional medical advice."
    )
    st.write("Data Source: [DailyMed](https://www.dailymed.nlm.nih.gov/dailymed/about-dailymed.cfm)")
    if st.button("Return to Dashboard", key="drug_map_return"):
        st.session_state.current_page = "dashboard"
        st.rerun()


def render_profile_page() -> None:
    products = load_fda_products()
    heading, action = st.columns([3, 1])
    with heading:
        st.markdown('<div class="section-label">Medication profile</div>', unsafe_allow_html=True)
        st.markdown("### Every medication gets its own profile")
    with action:
        if st.button("‹ Return to user dashboard", key="profile_return_dashboard", type="primary", use_container_width=True):
            st.session_state.current_page = "dashboard"
            st.rerun()
        if st.button("Add another medication", key="profile_add_medication", type="primary", use_container_width=True):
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
        directions_value = f'{record_values["Route"]} · {record_values["Frequency"]}'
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
                f'''<div class="profile-panel green"><div class="profile-kicker">Add it from the bottle</div><div class="profile-field"><strong>{escape(name)}</strong><span>Medication name</span></div><div class="profile-field"><strong>{record_values["Medication Type"]}</strong><span>Medication type</span></div><div class="profile-field"><strong>{record_values["Dosage"]}</strong><span>Dosage</span></div><div class="profile-field"><strong>{directions_value}</strong><span>Directions</span></div>{preferred_time_field}</div>''',
                unsafe_allow_html=True,
            )
            if medication_image:
                render_medication_image(medication_image, name)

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

render_account_bar()

if st.session_state.current_page == "dashboard":
    render_dashboard_page()
elif st.session_state.current_page == "medication_list":
    render_medication_list_page()
elif st.session_state.current_page == "add":
    render_add_medication_page()
elif st.session_state.current_page == "edit":
    render_edit_medication_page()
elif st.session_state.current_page == "interactions":
    render_medication_interactions_page()
elif st.session_state.current_page == "drug_map":
    render_drug_map_page()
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
                name=medication_name.strip().upper(),
                medication_type=medication_type,
                dosage=dosage.strip(),
                route=route,
                frequency=frequency.strip(),
                reminder_times=reminder_times,
                image_name=uploaded_image.name,
                image_bytes=uploaded_image.getvalue(),
                time_slots=time_slots,
            )
            st.success(f"{medication_name.strip().upper()} was added to the medication profile.")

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
                render_medication_image(medication_image, name)