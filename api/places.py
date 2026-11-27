"""State and city lists shared by the editor and the public filters."""

import sys
from collections import defaultdict
from pathlib import Path

from api.format import clean

PREDICTION = Path(__file__).resolve().parents[1] / "prediction"
if str(PREDICTION) not in sys.path:
    sys.path.insert(0, str(PREDICTION))

from institutes import HOME_STATES


def match_option(value, options):
    text = clean(value) or ""
    if not text:
        return ""
    for option in options:
        if option.casefold() == text.casefold():
            return option
    return None


def resolve_choice(value, options, current, message):
    text = clean(value) or ""
    if not text:
        return ""
    found = match_option(text, options)
    if found:
        return found
    current_text = (clean(current) or "").strip()
    if current_text and text.casefold() == current_text.casefold():
        return current_text
    raise ValueError(message)


def resolve_place(places, state, city, current_state, current_city):
    resolved_state = resolve_choice(
        state,
        places["states"],
        current_state,
        "Choose a state from the list.",
    )
    if not resolved_state and (clean(city) or ""):
        raise ValueError("Choose a state before the city.")
    options = []
    for key, values in places["cities"].items():
        if key.casefold() == resolved_state.casefold():
            options = values
            break
    same_state = (clean(current_state) or "").casefold() == resolved_state.casefold()
    resolved_city = resolve_choice(
        city,
        options,
        current_city if same_state else "",
        "Choose a city from the list for that state.",
    )
    return resolved_state, resolved_city


def resolve_stream(streams, value, current):
    return resolve_choice(value, streams, current, "Choose a stream from the list.")


def load_places(connection):
    known = {name.casefold(): name for name in HOME_STATES}
    cities = defaultdict(set)
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT state, city
            FROM states_cities
            WHERE is_active IS TRUE
              AND state IS NOT NULL AND btrim(state) <> ''
              AND city IS NOT NULL AND btrim(city) <> ''
            """
        )
        catalogue = cursor.fetchall()
        cursor.execute(
            """
            SELECT DISTINCT btrim(state) AS state, NULLIF(btrim(city), '') AS city
            FROM colleges
            WHERE state IS NOT NULL AND btrim(state) <> ''
            """
        )
        used = cursor.fetchall()
        cursor.execute(
            """
            SELECT DISTINCT btrim(category) AS category
            FROM colleges
            WHERE category IS NOT NULL AND btrim(category) <> ''
            ORDER BY 1
            """
        )
        streams = [row["category"] for row in cursor.fetchall()]
    for row in [*catalogue, *used]:
        state = row["state"].strip()
        key = known.get(state.casefold())
        if not key:
            key = state
            known[state.casefold()] = state
        city = row["city"]
        if city and str(city).strip():
            cities[key].add(str(city).strip())
    states = sorted(known.values(), key=str.casefold)
    return {
        "states": states,
        "cities": {
            state: sorted(cities.get(state, ()), key=str.casefold)
            for state in states
            if cities.get(state)
        },
        "streams": streams,
    }
