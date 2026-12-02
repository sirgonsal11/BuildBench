from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Literal
import re

ComponentType = Literal[
    "cpu", "gpu", "ram", "storage",
    "motherboard", "psu", "case", "cooler",
]


@dataclass
class ComponentCandidate:
    """Shared structure for component recommendations."""
    component_type: ComponentType
    name: str
    price: Decimal | None = None
    currency: str = "USD"
    specifications: dict = field(default_factory=dict)
    metrics: dict = field(default_factory=dict)
    evidence: list[dict] = field(default_factory=list)


BENCHMARK_FIELDS = {
    "gpu": {
        "names": ("Videocard", "Videocard Name"),
        "scores": (
            "G3D Mark",
            "Passmark G3D Mark (higher is better)",
        ),
    },
    "cpu": {
        "names": ("CPU Name",),
        "scores": ("CPU Mark (higher is better)",),
    },
        "storage": {
        "names": ("Drive Name",),
        "scores": ("Disk Rating (higher is better)",),
    },
}

def storage_capacity_gb(name):
    """Read an explicit advertised capacity from a drive's name."""
    matches = re.findall(
        r"(?<![\w.])(\d+(?:\.\d+)?)\s*(TB|GB)\b",
        name.upper(),
    )

    capacities = {
        Decimal(value) * (1000 if unit == "TB" else 1)
        for value, unit in matches
    }

    # Don't guess when the name has no capacity or conflicting capacities.
    if len(capacities) != 1:
        return None

    capacity = capacities.pop()
    return capacity if capacity > 0 else None

def parse_component_rows(content, component_type):
    """Extract priced CPU, GPU, or storage benchmark records."""
    schema = BENCHMARK_FIELDS.get(component_type)
    if schema is None:
        return []

    records = []

    for line in content.splitlines():
        fields = {}

        for section in line.split("|"):
            key, separator, value = section.partition(":")
            if separator:
                fields[key.strip()] = value.strip()

        name = next(
            (fields[key] for key in schema["names"] if fields.get(key)),
            None,
        )
        score_text = next(
            (fields[key] for key in schema["scores"] if fields.get(key)),
            None,
        )
        price_text = fields.get("Price (USD)")

        if not name or not score_text or not price_text:
            continue

        try:
            price = Decimal(
                price_text.replace("$", "")
                .replace(",", "")
                .rstrip("*")
                .strip()
            )
            score = Decimal(score_text.replace(",", "").strip())
        except InvalidOperation:
            continue

        if not price.is_finite() or not score.is_finite():
            continue
        if price <= 0 or score <= 0:
            continue

        specifications = {}
        if component_type == "storage" and fields.get("Size"):
            specifications["reported_size"] = fields["Size"]

        records.append({
            "component_type": component_type,
            "name": name,
            "price": price,
            "score": score,
            "specifications": specifications,
            "row": line.strip(),
        })

    return records


def select_component_candidates(records, budget, limit=3):
    """Rank affordable benchmark records of a single component type.

    This is a performance shortlist, not a compatibility check.
    CPU and GPU benchmark scores must not be compared together.
    """
    try:
        budget = Decimal(str(budget))
    except InvalidOperation as exc:
        raise ValueError("Budget must be a positive number.") from exc

    if not budget.is_finite() or budget <= 0:
        raise ValueError("Budget must be a positive number.")

    limit = int(limit)
    if limit < 1:
        return []

    records = list(records)
    component_types = {
        record["component_type"] for record in records
    }

    if len(component_types) > 1:
        raise ValueError("Select candidates for one component type at a time.")

    candidates = [
        record for record in records
        if record["price"] <= budget
    ]

    candidates.sort(
        key=lambda record: (
            -record["score"],
            record["price"],
            record["name"],
        )
    )

    # Overlapping chunks and different sources can repeat a model.
    results = []
    seen_names = set()

    for record in candidates:
        name = record["name"].casefold()
        if name in seen_names:
            continue

        seen_names.add(name)
        results.append(record)

        if len(results) >= limit:
            break

    return results


# Compatibility wrappers for existing GPU-specific callers.
def parse_gpu_rows(content):
    return parse_component_rows(content, "gpu")


def select_gpu_candidates(records, budget, limit=3):
    return select_component_candidates(records, budget, limit)

COMPONENT_ALIASES = {
    "cpu": ("cpu", "processor"),
    "gpu": ("gpu", "graphics card", "video card"),
    "ram": ("ram", "memory"),
    "storage": ("ssd", "hdd", "storage", "hard drive"),
    "motherboard": ("motherboard", "mainboard"),
    "psu": ("psu", "power supply"),
    "case": ("case", "chassis"),
    "cooler": ("cooler", "cpu cooler"),
}


def extract_component_request(message):
    """Extract an explicit component and dollar budget from one message.

    Ambiguous budgets stay unassigned. Conversation follow-ups will
    need a separate step to combine this with earlier requirements.
    """
    text = message.casefold()

    # Avoid treating "CPU cooler" as a request for both CPU and cooler.
    component_text = text.replace("cpu cooler", "cooler")

    matches = []
    for component_type, aliases in COMPONENT_ALIASES.items():
        if any(
            re.search(rf"\b{re.escape(alias)}\b", component_text)
            for alias in aliases
        ):
            matches.append(component_type)

    component_type = matches[0] if len(matches) == 1 else None

    amounts = re.findall(
        r"\$\s*(\d+(?:,\d{3})*(?:\.\d{1,2})?)(?!\d|\.\d)",
        text,
    )

    amount = None
    if len(amounts) == 1:
        amount = Decimal(amounts[0].replace(",", ""))
        if amount <= 0:
            amount = None

    scope = None

    if amount is not None:
        whole_build = re.search(
            r"\b(?:whole|entire|total|full)\s+(?:pc|build|computer|system)\b",
            text,
        )

        if whole_build:
            scope = "build"
        elif component_type:
            aliases = COMPONENT_ALIASES[component_type]
            names = "|".join(re.escape(alias) for alias in aliases)

            explicit_component_budget = re.search(
                rf"\b(?:{names})\s+(?:alone|only|budget)\b",
                text,
            )

            if explicit_component_budget:
                scope = "component"

    return {
        "component_type": component_type,
        "budget_amount": amount,
        "budget_scope": scope,
    }

def resolve_component_request(message, history=(), query_type="NEW"):
    """Resolve a related follow-up using earlier user-supplied details."""
    current = extract_component_request(message)

    # US8 determines whether the message relates to earlier turns.
    if query_type not in ("FOLLOW_UP", "HYBRID"):
        return current

    previous = None

    for turn in reversed(history):
        if turn.get("role") != "user":
            continue

        parsed = extract_component_request(turn.get("content", ""))

        if parsed["component_type"] is not None:
            previous = parsed
            break

    if previous is None:
        return current

    # Changing components must not reuse the earlier component's budget.
    if (
        current["component_type"] is not None
        and current["component_type"] != previous["component_type"]
    ):
        return current

    resolved = dict(current)
    resolved["component_type"] = (
        current["component_type"] or previous["component_type"]
    )

    text = message.casefold()

    # Scope can be supplied without repeating the dollar amount.
    if re.search(
        r"\b(?:whole|entire|total|full)\s+(?:pc|build|computer|system)\b",
        text,
    ):
        resolved["budget_scope"] = "build"
    else:
        aliases = COMPONENT_ALIASES[resolved["component_type"]]
        names = "|".join(re.escape(alias) for alias in aliases)

        if re.search(rf"\b(?:{names})\s+(?:alone|only)\b", text):
            resolved["budget_scope"] = "component"

    if resolved["budget_amount"] is None:
        resolved["budget_amount"] = previous["budget_amount"]

        if resolved["budget_scope"] is None:
            resolved["budget_scope"] = previous["budget_scope"]

    return resolved