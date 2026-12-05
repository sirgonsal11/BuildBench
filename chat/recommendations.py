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
        if component_type == "storage":
            specifications["reported_size"] = fields.get("Size")
            specifications["capacity_gb"] = storage_capacity_gb(name)
            specifications["drive_type"] = (
                "ssd" if re.search(r"\bSSD\b", name, re.IGNORECASE)
                else None
            )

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


# These helpers are deliberately conservative: an unclear target or amount
# stays unknown rather than silently becoming a budget filter.
_COMPONENT_PATTERN = '|'.join(
    re.escape(alias)
    for alias in sorted(
        {alias for aliases in COMPONENT_ALIASES.values() for alias in aliases},
        key=len, reverse=True,
    )
)
_ALIAS_TO_COMPONENT = {
    alias: component for component, aliases in COMPONENT_ALIASES.items()
    for alias in aliases
}
_MONEY = re.compile(
    r'\$\s*(?P<dollar>[+-]?\d(?:[\d,]*\d)?(?:\.\d+)?(?:\s*k\b)?)'
    r'|(?P<usd>[+-]?\d(?:[\d,]*\d)?(?:\.\d+)?(?:\s*k\b)?)\s*(?:usd|dollars?)\b',
    re.IGNORECASE,
)
_NUMBER = re.compile(r'\d+(?:\.\d{1,2})?|\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?')
_BUILD_SCOPE = re.compile(
    r'\b(?:whole|entire|total|full)\s+(?:pc|build|computer|system)\b'
    r'|\b(?:pc|build|computer|system)\s+budget\b'
    r'|\$\s*\d[\d,.]*(?:\s*k)?\s+to\s+(?:build|buy)\s+'
    r'(?:(?:a|my|the)\s+)?(?:(?:gaming|new|desktop)\s+)*(?:pc|computer|system)\b'
)
_OWNED = re.compile(r'\b(?:i (?:already )?(?:have|own)|already have|currently (?:have|use)|my current)\b')
_REQUEST = re.compile(
    r'\b(?:recommend|choose|buy|buying|need|want|suggest|looking for|which|what|upgrade|instead)\b'
)


def _explicit_component_target(text):
    """Find a component being requested, rather than a build preference."""
    names = rf'(?:{_COMPONENT_PATTERN})'
    return bool(re.search(
        rf'\b(?:recommend|suggest|choose|buy|buying|upgrade|looking for|'
        rf'start with|focus on|switch to)\s+(?:(?:me|a|an|the|new|good|better)\s+)*{names}\b'
        rf'|\b(?:which|what)\s+(?:(?:new|good|better)\s+)*{names}\b'
        rf'|\b{names}\s+(?:should i (?:buy|get|choose)|budget|alone|only)\b'
        rf'|\b(?:need|want)\s+(?:(?:a|an|the|new)\s+)*{names}\s+instead\b', text
    ))


def _whole_build_target(text):
    """Recognize requests for a build and tower-only budget clarification."""
    return bool(re.search(
        r'\b(?:recommend|suggest|choose|plan|give me|need|want)\s+'
        r'(?:(?:a|an|the|my|new|first|starting|gaming|desktop|complete|full)\s+)*'
        r'(?:pc(?:\s+build)?|computer|build|system)\b'
        r'|\b(?:whole|entire|complete|full)\s+build\b'
        r'|\b(?:tower only|just the tower|tower itself)\b', text
    ))


def _empty_request():
    return {'component_type': None, 'budget_amount': None, 'budget_scope': None}


def _request_details(message):
    text = message.casefold().replace('cpu cooler', 'cooler')
    mentions, preferred = set(), set()
    component_scope = False
    multi_target = False
    for clause in re.split(r'[!?;]|\.(?=\s|$)', text):
        found = list(re.finditer(rf'\b({_COMPONENT_PATTERN})\b', clause))
        for i, match in enumerate(found):
            component = _ALIAS_TO_COMPONENT[match.group(1)]
            prefix, suffix = clause[:match.start()], clause[match.end():]
            explicit = re.match(r'\s+(?:budget|alone|only)\b', suffix)
            owned = list(_OWNED.finditer(prefix))
            # A later purchase request in the same clause can override ownership.
            if owned and not explicit:
                ownership_text = prefix[owned[-1].end():]
                if not _REQUEST.search(ownership_text) and not _MONEY.search(ownership_text):
                    continue
            mentions.add(component)
            requested = _REQUEST.search(prefix) and not any(
                _ALIAS_TO_COMPONENT[m.group(1)] != component for m in found[:i]
            )
            if explicit or requested:
                preferred.add(component)
            if explicit:
                component_scope = True
            if i + 1 < len(found):
                between = clause[match.end():found[i + 1].start()]
                if re.fullmatch(r'\s*(?:and|or|/|&)\s*(?:a\s+)?', between):
                    multi_target = True

    targets = preferred or mentions
    component = next(iter(targets)) if len(targets) == 1 and not multi_target else None
    scope = 'build' if _BUILD_SCOPE.search(text) else None
    if component and scope is None:
        names = '|'.join(re.escape(a) for a in COMPONENT_ALIASES[component])
        if component_scope or re.search(
            rf'\b(?:{names})\b\s*(?:for\s+)?(?:under|below|up to|at most|less than)\b'
            rf'|\b(?:{names})\b\s+for\s+\$\s*\d'
            rf'|\b(?:for|on)\s+(?:(?:just|only)\s+)?(?:the\s+|a\s+)?(?:{names})\b'
            rf'|\b(?:just|only)\s+(?:the\s+|a\s+)?(?:{names})\b', text
        ):
            scope = 'component'

    money = list(_MONEY.finditer(text))
    money_mentioned = bool(money or re.search(r'[$€£]|\b(?:usd|dollars?|euros?|gbp)\b', text))
    amount = None
    if len(money) == 1 and not re.search(r'[€£]|\b(?:eur|euros?|gbp)\b', text):
        match = money[0]
        raw = (match.group('dollar') or match.group('usd')).strip()
        multiplier = Decimal(1000) if raw.endswith('k') else Decimal(1)
        number = raw[:-1].strip() if raw.endswith('k') else raw
        # Reject partial tokens, malformed grouping, negative amounts and ranges.
        tail = text[match.end():]
        invalid_tail = re.match(r'\w|,\d|\.\d|\s*(?:-|–|to)\s*\$?\d', tail)
        negative_prefix = match.start() > 0 and text[match.start() - 1] == '-'
        if _NUMBER.fullmatch(number) and not invalid_tail and not negative_prefix:
            amount = Decimal(number.replace(',', '')) * multiplier
            if amount <= 0:
                amount = None

    if component and scope is None and amount is not None:
        named_components = {
            _ALIAS_TO_COMPONENT[m.group(1)]
            for m in re.finditer(rf'\b({_COMPONENT_PATTERN})\b', text)
        }
        if len(named_components) == 1 and re.match(
            r'\s+(?:(?:just|only)\s+)?(?:on|for)\s+'
            r'(?:it|(?:this|that)\s+(?:part|component)|a\s+new\s+one)\b',
            text[money[0].end():],
        ):
            scope = 'component'

    whole_build = _whole_build_target(text) and not _explicit_component_target(text)
    if whole_build:
        component, scope = None, 'build'

    return {
        '_whole_build': whole_build,
        '_explicit_target': _explicit_component_target(text),
        'component_type': component,
        'budget_amount': amount,
        'budget_scope': scope,
        '_money_mentioned': money_mentioned,
        '_ambiguous_target': multi_target or len(targets) > 1,
        '_reset': bool(re.search(r'\b(?:start over|new topic|forget (?:that|the previous))\b', text)),
    }


def extract_component_request(message):
    """Extract one requested component and an explicit USD budget.

    Supports dollar/ USD notation and k suffixes. Ranges, multiple amounts,
    unsupported currencies and ambiguous component choices remain unknown.
    """
    details = _request_details(message)
    return {key: details[key] for key in _empty_request()}


def _merge_request(state, message):
    details = _request_details(message)
    component = details['component_type']
    if details['_whole_build']:
        state = dict(state, component_type=None)
    elif (state['component_type'] is None and state['budget_scope'] == 'build'
          and not details['_explicit_target']
          and details['budget_scope'] != 'component'
          and not details['_reset']):
        # A case size, installed CPU, or memory preference is not a new target.
        component = None
    if details['_reset'] or details['_ambiguous_target']:
        state = _empty_request()
    if component and component != state['component_type']:
        state = _empty_request()
    else:
        state = dict(state)
    if component:
        state['component_type'] = component
    if details['_money_mentioned']:
        # An unclear replacement budget must not leave the old filter active.
        state['budget_amount'] = details['budget_amount']
    if details['budget_scope']:
        state['budget_scope'] = details['budget_scope']
    elif state['component_type'] and re.search(
        r'\b(?:just|only)\s+(?:that|this|the)\s+(?:part|component)\b',
        message.casefold(),
    ):
        state['budget_scope'] = 'component'
    return state


def resolve_component_request(message, history=(), query_type='NEW'):
    """Replay user-supplied requirements for a related recommendation turn.

    Assistant prices never become a user budget. NEW ignores history;
    changing the requested component clears its previous allowance.
    No model call or persistent server-side session is required.
    """
    if query_type not in ('FOLLOW_UP', 'HYBRID'):
        return extract_component_request(message)
    state = _empty_request()
    pending_allowance = False
    for turn in [*history, {'role': 'user', 'content': message}]:
        content = turn.get('content')
        if not isinstance(content, str):
            continue
        if turn.get('role') == 'assistant':
            # Only our exact clarification can establish what a short budget
            # answer means. Prices mentioned by the model remain irrelevant.
            pending_allowance = (
                state['component_type'] is not None
                and (state['budget_scope'] == 'build'
                     or state['budget_amount'] is None)
                and content == recommendation_clarification(state)
            )
        elif turn.get('role') == 'user':
            details = _request_details(content)
            updated = _merge_request(state, content)
            if (pending_allowance
                    and updated['component_type'] == state['component_type']
                    and details['budget_amount'] is not None
                    and details['budget_scope'] is None
                    and not details['_reset']
                    and not details['_ambiguous_target']):
                updated['budget_scope'] = 'component'
            state = updated
            pending_allowance = False
    return state


_COMPONENT_LABELS = {
    'cpu': 'CPU', 'gpu': 'graphics card', 'ram': 'RAM', 'storage': 'storage',
    'motherboard': 'motherboard', 'psu': 'power supply', 'case': 'case',
    'cooler': 'CPU cooler',
}


def recommendation_clarification(request):
    """Return a budget question, or None when component retrieval can proceed.

    These are application-authored questions, not dataset claims. They require
    no citations and no answer-generation call. The router still determines
    whether the current turn is a recommendation request.
    """
    component = _COMPONENT_LABELS.get(request.get('component_type'))
    amount = request.get('budget_amount')
    scope = request.get('budget_scope')
    if component is None:
        return ('Which PC component would you like help choosing, and what is '
                'your budget for that component?')
    if scope == 'build':
        total = f"${amount:,.2f}".removesuffix('.00') if amount is not None else None
        opening = (f"Understood—{total} is for the whole PC. " if total else
                   "Understood—that budget covers the whole PC. ")
        return opening + f"How much of it would you like to allocate to the {component}?"
    if amount is None:
        return f"What is your budget in USD for the {component} alone?"
    if scope != 'component':
        budget = f"${amount:,.2f}".removesuffix('.00')
        return f"Is the {budget} budget for the {component} alone, or for the whole PC?"
    return None


def filter_storage_records(records, minimum_gb, require_ssd=False):
    """Keep drives with evidence that they meet the storage requirements."""
    minimum_gb = Decimal(str(minimum_gb))

    if not minimum_gb.is_finite() or minimum_gb <= 0:
        raise ValueError("Minimum capacity must be a positive number.")

    matches = []

    for record in records:
        if record["component_type"] != "storage":
            continue

        specs = record.get("specifications", {})
        capacity = specs.get("capacity_gb")

        if capacity is None or capacity < minimum_gb:
            continue
        if require_ssd and specs.get("drive_type") != "ssd":
            continue

        matches.append(record)

    return matches
def resolve_storage_requirements(message, history=(), query_type='NEW'):
    """Replay explicit storage requirements; never use assistant suggestions.

    Capacity uses advertised decimal GB (1 TB = 1000 GB). Unknown or multiple
    capacities are not guessed. Changing components or starting over clears
    storage constraints; a budget-only follow-up preserves them.
    """
    state = _empty_request()
    constraints = {'minimum_gb': None, 'require_ssd': False}
    turns = list(history) if query_type in ('FOLLOW_UP', 'HYBRID') else []
    for turn in [*turns, {'role': 'user', 'content': message}]:
        text = turn.get('content')
        if turn.get('role') != 'user' or not isinstance(text, str):
            continue
        details = _request_details(text)
        updated = _merge_request(state, text)
        if (details['_reset'] or details['_ambiguous_target']
                or updated['component_type'] != 'storage'
                or state['component_type'] != 'storage'):
            constraints = {'minimum_gb': None, 'require_ssd': False}
        state = updated
        if state['component_type'] != 'storage':
            continue

        # Existing hardware is context, not a requested minimum capacity.
        clauses = []
        for clause in re.split(r'[!?;]|\.(?=\s|$)', text.casefold()):
            owned = list(_OWNED.finditer(clause))
            if owned and not _REQUEST.search(clause[owned[-1].end():]):
                continue
            clauses.append(clause)
        requested = ' '.join(clauses)
        # RAM and VRAM sizes are not drive capacities.
        requested = re.sub(r'\b\d+(?:\.\d+)?\s*(?:gb|tb)\s+(?:ram|memory|vram)\b', '', requested)
        if re.search(r'\b\d+(?:\.\d+)?\s*(?:tb|gb)\b', requested):
            constraints['minimum_gb'] = storage_capacity_gb(requested)
        if re.search(r'\b(?:any capacity|no (?:minimum )?capacity requirement)\b', requested):
            constraints['minimum_gb'] = None
        ssd = bool(re.search(r'\bssd\b|solid[- ]state', requested))
        hdd = bool(re.search(r'\bhdd\b|hard drive', requested))
        if ssd or hdd:
            # HDD-only and either-type requests relax the SSD-only filter.
            constraints['require_ssd'] = ssd and not hdd and not re.search(
                r'\b(?:not|no|without)\s+(?:an?\s+)?ssd\b|ssd\s+(?:is\s+)?(?:not required|optional)',
                requested,
            )
            constraints['require_ssd'] = bool(constraints['require_ssd'])
    return constraints
