import re
from datetime import datetime
from typing import Any, TypeAlias

Record: TypeAlias = dict[str, Any]
OutputValue: TypeAlias = str | int | bool
OutputRecord: TypeAlias = dict[str, OutputValue]
ParkPickup: TypeAlias = dict[str, str]


DIRECTION_BY_CODE: dict[int, str] = {
    0: "outbound",
    1: "inbound",
    2: "inbound",
    3: "internal",
}


DISPOSITIONS: tuple[tuple[str, str], ...] = (
    ("Announce-Park-Info", "announce-park-info"),
    ("Playback Done", "announce-park-info"),
    ("Park: Orig", "call parked"),
    ("Park: Term", "call parked"),
    ("Not found", "not found"),
    ("No digit", "no digit"),
    ("Reject", "blocked"),
)

PARENT_DIALED: dict[str, str] = {}
PARENT_START: dict[str, str] = {}
PARK_PICKUPS: dict[str, ParkPickup] = {}
OFFNET_TRANSFER_PARENTS: set[str] = set()


def value(record: Record, key: str, default: str = "") -> str:
    raw = record.get(key)
    if raw is None:
        return default
    return str(raw)


def sip_user(uri: object) -> str:
    if not uri:
        return ""
    match = re.match(r"[^:]+:([^@]+)@", str(uri))
    return match.group(1) if match else str(uri)


def clean_number(raw: object, strip_country: bool = True) -> str:
    if raw is None:
        return ""
    text = str(raw)
    if text == "":
        return ""
    if text.startswith("*"):
        return "*" + re.sub(r"\D", "", text[1:])
    digits = re.sub(r"\D", "", text)
    if strip_country and len(digits) == 11 and digits.startswith("1"):
        return digits[1:]
    return digits or text


def normalized_party_number(raw: object, uri: object = None) -> str:
    uri_user = sip_user(uri)
    if uri_user.startswith("+") and not uri_user.startswith("+1"):
        return uri_user
    return clean_number(uri_user or raw)


def user_value(raw: object) -> str:
    if raw is None:
        return ""
    return clean_number(raw, strip_country=False)


def timestamp(raw: object) -> str:
    raw_text = str(raw)
    base = raw_text.split("[", 1)[0].replace("Z", "")
    dt = datetime.fromisoformat(base)
    if "[America/Los_Angeles]" in raw_text:
        return f"{dt:%Y/%m/%d %H:%M:%S}"
    hour = "00" if dt.hour == 0 else str(dt.hour)
    return f"{dt:%m/%d/%Y} {hour}:{dt:%M:%S}"


def seconds_between(start: object, end: object) -> int:
    start_dt = datetime.fromisoformat(str(start).split("[", 1)[0].replace("Z", ""))
    end_dt = datetime.fromisoformat(str(end).split("[", 1)[0].replace("Z", ""))
    return max(0, int((end_dt - start_dt).total_seconds()))


def is_external_number(raw: object) -> bool:
    digits = clean_number(raw, strip_country=False)
    return len(digits) >= 10


def has_external_term(record: Record) -> bool:
    term_user = record.get("call-term-user")
    term_uri_user = sip_user(record.get("call-term-to-uri"))
    term_caller = record.get("call-term-caller-id")
    return (
        is_external_number(term_user)
        or is_external_number(term_uri_user)
        or is_external_number(term_caller)
    )


def is_park_pickup_record(record: Record) -> bool:
    return (
        value(record, "call-through-action") == ""
        and value(record, "call-term-call-id") in PARK_PICKUPS
    )


def classify_direction(record: Record) -> str:
    code = record.get("call-direction")
    direction_code = code if isinstance(code, int) else None
    action = value(record, "call-through-action")
    orig_user = record.get("call-orig-user")
    term_user = record.get("call-term-user")

    pickup = PARK_PICKUPS.get(value(record, "call-term-call-id"))
    if is_park_pickup_record(record) and pickup:
        return pickup["direction"]
    if action == "spawn_term":
        return "outbound"
    if action == "spawn_orig":
        return "inbound"
    if (
        action == "QueueDispatch"
        and value(record, "call-term-to-uri") == "Announce-Park-Info"
    ):
        return "outbound"
    if value(record, "call-term-to-uri") == "Announce-Park-Info":
        return "internal"
    if (
        action == "MoveTo"
        and record.get("call-orig-domain")
        and has_external_term(record)
    ):
        return "outbound"
    if (
        action == "ForwardAlways"
        and record.get("call-orig-domain")
        and direction_code == 0
    ):
        return "outbound"
    if (
        action == "QueueSDispatch"
        and direction_code == 0
        and user_value(record.get("call-through-user")) == "0"
        and term_user not in (None, "")
    ):
        return "internal"
    if direction_code == 0 and is_external_number(record.get("call-orig-request-user")):
        return "outbound"
    if (
        orig_user not in (None, "")
        and term_user not in (None, "")
        and (
            direction_code in (1, 3)
            or not is_external_number(record.get("call-orig-request-user"))
        )
    ):
        return "internal"
    if direction_code in (1, 2) and not record.get("call-orig-domain"):
        return "inbound"
    if orig_user not in (None, "") and term_user not in (None, ""):
        if not has_external_term(record):
            return "internal"
    if direction_code is None:
        return "internal"
    return DIRECTION_BY_CODE.get(direction_code, "internal")


def base_duration(record: Record, direction: str) -> int:
    if (
        direction == "outbound"
        and record.get("call-through-action") == "MoveTo"
        and record.get("call-disposition-direction") == "routing"
        and not value(record, "call-orig-request-user").startswith("*")
        and (
            record.get("call-direction") == 3
            or (
                value(record, "call-disconnect-reason-text") == "Orig: Bye"
                and value(record, "core-server").startswith("rn")
            )
        )
    ):
        return seconds_between(
            record["call-batch-start-datetime"], record["call-disconnect-datetime"]
        )
    if (
        direction == "outbound"
        and value(record, "call-disconnect-reason-text") == "Call completed elsewhere"
    ):
        return seconds_between(
            record["call-batch-start-datetime"], record["call-disconnect-datetime"]
        )
    if (
        direction == "inbound"
        and record.get("call-through-action") == "MoveTo"
        and record.get("call-disposition-direction") == "routing"
        and has_external_term(record)
        and offnet_transfer_candidate(record)
    ):
        return seconds_between(
            record["call-batch-start-datetime"], record["call-disconnect-datetime"]
        )
    return int(
        record.get("call-batch-total-duration-seconds")
        or record.get("call-total-duration-seconds")
        or 0
    )


def source_for(record: Record, direction: str) -> str:
    if direction == "outbound":
        if (
            value(record, "call-through-action") == "QueueDispatch"
            and value(record, "call-term-to-uri") == "Announce-Park-Info"
        ):
            return clean_number(record.get("call-orig-request-user"))
        if value(record, "call-through-action") == "spawn_term":
            return clean_number(
                record.get("call-orig-from-user") or record.get("call-orig-caller-id")
            )
        return user_value(
            record.get("call-orig-user") or record.get("call-orig-from-user")
        )
    if direction == "internal":
        if value(record, "call-term-to-uri") == "Announce-Park-Info":
            return user_value(
                record.get("call-orig-user") or record.get("call-orig-from-user")
            )
        if value(record, "call-term-to-uri") == "Retrieve-Call":
            return user_value(
                record.get("call-orig-user") or record.get("call-orig-from-user")
            )
        if (
            value(record, "call-through-action") == "QueueSDispatch"
            and user_value(record.get("call-through-user")) == "0"
        ):
            return user_value(
                record.get("call-orig-user") or record.get("call-orig-from-user")
            )
        return value(record, "call-orig-from-user") or user_value(
            record.get("call-orig-user")
        )
    pickup = PARK_PICKUPS.get(value(record, "call-term-call-id"))
    if pickup and is_park_pickup_record(record):
        return user_value(
            record.get("call-orig-from-user") or record.get("call-orig-user")
        )
    return normalized_party_number(
        record.get("call-orig-from-user") or record.get("call-orig-caller-id"),
        record.get("call-orig-from-uri"),
    )


def dialed_for(record: Record, direction: str) -> str:
    if direction == "outbound":
        term_to = sip_user(record.get("call-term-to-uri"))
        if (
            value(record, "call-through-action") == "QueueDispatch"
            and value(record, "call-term-to-uri") == "Announce-Park-Info"
        ):
            return clean_number(record.get("call-orig-from-user"))
        if value(record, "call-through-action") == "spawn_term" and value(
            record, "call-orig-to-user"
        ).startswith("X"):
            return value(record, "call-orig-to-user")
        if has_external_term(record):
            if value(record, "call-through-action") == "spawn_term" and value(
                record, "call-orig-to-user"
            ).startswith("X"):
                return value(record, "call-orig-to-user")
            return clean_number(
                sip_user(record.get("call-orig-request-uri"))
                or record.get("call-orig-request-user")
                or term_to
            )
        if is_external_number(record.get("call-orig-request-user")):
            return clean_number(
                sip_user(record.get("call-orig-request-uri"))
                or record.get("call-orig-request-user")
            )
        return user_value(
            record.get("call-orig-request-user") or record.get("call-term-user")
        )
    if value(record, "call-orig-to-user").startswith("X"):
        if value(record, "call-through-action") == "spawn_orig":
            parent_dialed = PARENT_DIALED.get(value(record, "call-parent-call-id"))
            if parent_dialed:
                return parent_dialed
        return clean_number(sip_user(record.get("call-orig-to-uri")))
    pickup = PARK_PICKUPS.get(value(record, "call-term-call-id"))
    if pickup and pickup["direction"] == "inbound":
        return pickup["dialed"]
    if direction == "internal":
        if value(record, "call-term-to-uri") == "Announce-Park-Info":
            return clean_number(record.get("call-orig-request-user"))
        request = record.get("call-orig-request-user")
        if request not in (None, ""):
            if is_external_number(request):
                return clean_number(request)
            return user_value(request)
        return user_value(record.get("call-term-user"))
    return clean_number(
        record.get("call-orig-request-user") or record.get("call-orig-to-user")
    )


def users_for(record: Record, direction: str) -> tuple[str, str]:
    if direction == "inbound":
        src = (
            user_value(record.get("call-orig-user"))
            if record.get("call-orig-domain")
            else ""
        )
        pickup = PARK_PICKUPS.get(value(record, "call-term-call-id"))
        if pickup and is_park_pickup_record(record):
            return src, user_value(record.get("call-orig-request-user"))
        term_uri_user = sip_user(record.get("call-term-to-uri"))
        if (
            value(record, "call-through-action") == "QueueSDispatch"
            and value(record, "call-disconnect-reason-text") == "Orig: Bye"
            and int(record.get("call-talking-duration-seconds") or 0) > 120
        ):
            return user_value(record.get("call-term-user")), ""
        if (
            value(record, "call-disconnect-reason-text") == "Transferred"
            and term_uri_user
            and term_uri_user != user_value(record.get("call-term-user"))
        ):
            return src, user_value(record.get("call-term-user"))
        dst_source = (
            user_value(term_uri_user)
            if record.get("call-direction") == 1
            and value(record, "call-through-action") not in ("spawn_orig", "spawn_term")
            and term_uri_user
            and term_uri_user != "no-reply"
            and not term_uri_user.startswith("+")
            and not is_external_number(term_uri_user)
            else None
        )
        dst = dst_source or user_value(
            record.get("call-term-user")
            if record.get("call-term-user") is not None
            else record.get("call-through-user")
        )
        return src, dst
    if direction == "outbound":
        src = user_value(
            record.get("call-orig-user") or record.get("call-orig-from-user")
        )
        dst = ""
        if value(record, "call-through-action") == "spawn_term":
            src = ""
        pickup = PARK_PICKUPS.get(value(record, "call-term-call-id"))
        if pickup and is_park_pickup_record(record):
            return src, user_value(record.get("call-orig-request-user"))
        if record.get("call-direction") == 3 and has_external_term(record):
            dst = user_value(
                record.get("call-through-user") or record.get("call-term-user")
            )
        elif record.get("call-through-action") in ("spawn_term", "") and record.get(
            "call-term-user"
        ):
            dst = user_value(record.get("call-term-user"))
        return src, dst
    internal_src = user_value(
        record.get("call-orig-user") or record.get("call-orig-from-user")
    )
    if value(record, "call-term-to-uri") == "Announce-Park-Info":
        internal_src = user_value(record.get("call-orig-from-user"))
    if (
        value(record, "call-disconnect-reason-text") == "Transferred"
        and value(record, "call-through-action") == ""
        and value(record, "call-term-to-uri") != "Retrieve-Call"
        and value(record, "call-orig-from-user") != internal_src
    ):
        internal_src = ""
    internal_dst = user_value(record.get("call-term-user"))
    term_uri_user = sip_user(record.get("call-term-to-uri"))
    if value(record, "call-term-to-uri") == "Announce-Park-Info":
        internal_dst = ""
    if (
        value(record, "call-through-action") == "ForwardSRing"
        and value(record, "call-disconnect-reason-text") == "Term: Bye"
        and int(record.get("call-batch-total-duration-seconds") or 0) <= 10
    ):
        internal_dst = ""
    if (
        value(record, "call-disconnect-reason-text") == "Transferred"
        and term_uri_user
        and not is_external_number(term_uri_user)
    ):
        internal_dst = user_value(term_uri_user)
    return internal_src, internal_dst


def remote_dnis(record: Record, direction: str) -> tuple[str, str]:
    if direction == "internal":
        return "", ""

    source = normalized_party_number(
        record.get("call-orig-from-user") or record.get("call-orig-caller-id"),
        record.get("call-orig-from-uri"),
    )
    term_to = sip_user(record.get("call-term-to-uri"))
    remote1 = ""
    remote2 = ""

    if direction == "outbound":
        if (
            value(record, "call-through-action") == "QueueDispatch"
            and value(record, "call-term-to-uri") == "Announce-Park-Info"
        ):
            dialed = clean_number(record.get("call-orig-from-user"))
            return clean_number(record.get("call-orig-request-user")), dialed
        if value(record, "call-through-action") == "spawn_term":
            return (
                clean_number(
                    record.get("call-orig-from-user")
                    or record.get("call-orig-caller-id")
                ),
                remote2,
            )
        pickup = PARK_PICKUPS.get(value(record, "call-term-call-id"))
        if pickup and is_park_pickup_record(record):
            return pickup["source"], remote2
        if value(
            record, "call-through-action"
        ) == "ForwardAlways" and is_external_number(
            record.get("call-orig-request-user")
        ):
            return clean_number(record.get("call-orig-request-user")), remote2
        if is_external_number(
            record.get("call-orig-request-user")
        ) and not has_external_term(record):
            return clean_number(record.get("call-orig-request-user")), remote2
        if has_external_term(record):
            remote_source = (
                term_to
                if is_external_number(term_to)
                else record.get("call-term-caller-id")
            )
            remote1 = clean_number(
                remote_source or record.get("call-orig-request-user")
            )
        if (
            record.get("call-direction") == 3
            and record.get("call-disposition-direction") == "routing"
        ):
            remote1 = clean_number(record.get("call-term-caller-id") or term_to)
        return remote1, remote2

    if record.get("call-disconnect-reason-text") in ("Reject",):
        remote1 = source
    elif reason_is_no_digit(record):
        remote1 = source
    elif value(record, "call-through-action") in (
        "QueueSDispatch",
        "QueueDispatch",
        "XferSup",
        "MoveTo",
        "ForwardAlways",
        "spawn_orig",
        "spawn_term",
        "",
    ):
        pickup = PARK_PICKUPS.get(value(record, "call-term-call-id"))
        if pickup and is_park_pickup_record(record):
            remote1 = pickup["source"]
            return remote1, remote2
        if (
            value(record, "call-through-action") == "QueueDispatch"
            and value(record, "call-disconnect-reason-text") == "Park: Orig"
            and has_external_term(record)
        ):
            remote1 = source
            remote2 = clean_number(record.get("call-term-caller-id") or term_to)
            return remote1, remote2
        if record.get("call-through-action") in (
            "XferSup",
            "MoveTo",
        ) or is_external_number(record.get("call-orig-from-user")):
            remote1 = source
    if (
        has_external_term(record)
        and record.get("call-disposition-direction") == "routing"
    ):
        if offnet_transfer_candidate(record):
            remote2 = clean_number(record.get("call-term-caller-id") or term_to)
            remote1 = source
        else:
            remote1 = clean_number(record.get("call-term-caller-id") or term_to)
    elif (
        value(record, "call-through-action") == "XferSup"
        and has_external_term(record)
        and offnet_transfer_candidate(record)
    ):
        remote2 = clean_number(record.get("call-term-caller-id") or term_to)
        remote1 = source
    return remote1, remote2


def reason_is_no_digit(record: Record) -> bool:
    return value(record, "call-disconnect-reason-text") == "No digit"


def disposition_for(record: Record) -> str:
    if value(record, "call-term-to-uri") == "Retrieve-Call":
        return "retrieve call"
    if (
        value(record, "call-through-action") == "QueueDispatch"
        and value(record, "call-term-to-uri") == "Announce-Park-Info"
    ):
        return "offnet agent"
    if value(record, "call-disconnect-reason-text") == "Call completed elsewhere":
        return "call completed elsewhere"
    reason = value(record, "call-disconnect-reason-text")
    for needle, result in DISPOSITIONS:
        if reason == needle:
            return result
    if reason == "Transferred":
        return "transferred"
    if (
        record.get("call-through-action") == "spawn_orig"
        and user_value(record.get("call-term-user")) != "601"
    ):
        return ""
    if record.get("call-through-action") in ("spawn_orig", "spawn_term"):
        return "time in park"
    if is_park_pickup_record(record):
        return "park pickup"
    if (
        record.get("call-direction") == 2
        and int(record.get("call-batch-total-duration-seconds") or 0) > 0
        and user_value(record.get("call-term-user")) != "0"
    ):
        return "missed"
    return ""


def bill_for(record: Record, normalized: OutputRecord) -> bool:
    disposition = str(normalized["disposition"])
    direction = str(normalized["direction"])

    if direction == "internal":
        return False
    if disposition in {"blocked", "not found", "retrieve call", "announce-park-info"}:
        return False
    if disposition == "transferred":
        parent_id = value(record, "call-parent-call-id")
        return parent_id in OFFNET_TRANSFER_PARENTS
    if (
        direction == "outbound"
        and int(normalized["duration"]) == 0
        and disposition == ""
    ):
        return False
    return True


def normalize_record(record: Record) -> OutputRecord:
    direction = classify_direction(record)
    src_user, dst_user = users_for(record, direction)
    remote1, remote2 = remote_dnis(record, direction)
    disposition = disposition_for(record)

    if disposition == "transferred" and direction not in ("inbound", "internal"):
        disposition = ""
    if disposition == "transferred" and record.get("call-through-action") not in (
        "QueueSDispatch",
    ):
        disposition = ""
    if disposition == "transferred" and user_value(
        record.get("call-through-user")
    ) not in ("0", "1"):
        disposition = ""

    normalized: OutputRecord = {
        "call_id": value(record, "id"),
        "domain": value(record, "domain"),
        "src_user": src_user,
        "dst_user": dst_user,
        "start_time": timestamp(
            PARENT_START.get(value(record, "call-parent-call-id"))
            if value(record, "call-through-action") == "spawn_term"
            and PARENT_START.get(value(record, "call-parent-call-id"))
            else record.get("call-batch-start-datetime")
            or record.get("call-start-datetime")
        ),
        "duration": base_duration(record, direction),
        "source_number": source_for(record, direction),
        "dialed_number": dialed_for(record, direction),
        "remote_dnis1": remote1,
        "remote_dnis2": remote2,
        "direction": direction,
        "disposition": disposition,
    }
    normalized["bill"] = bill_for(record, normalized)
    return normalized


def needs_offnet_expansion(record: Record, primary: OutputRecord) -> bool:
    return (
        primary["direction"] == "inbound"
        and has_external_term(record)
        and value(record, "call-through-action") in ("MoveTo", "XferSup")
        and (
            record.get("call-disposition-direction") == "routing"
            or value(record, "call-through-action") == "XferSup"
        )
        and offnet_transfer_candidate(record)
    )


def offnet_transfer_candidate(record: Record) -> bool:
    if value(record, "call-through-action") == "XferSup":
        return not value(record, "call-term-domain")
    return (
        len(user_value(record.get("call-term-user") or record.get("call-through-user")))
        >= 3
    )


def offnet_expansion(record: Record, primary: OutputRecord) -> OutputRecord:
    duration = int(primary["duration"])
    start_time = str(primary["start_time"])
    if record.get("call-through-action") == "XferSup":
        duration = seconds_between(
            record["call-start-datetime"], record["call-disconnect-datetime"]
        )
        start_time = timestamp(record.get("call-start-datetime"))
    remote = str(primary["remote_dnis2"]) or clean_number(
        record.get("call-term-caller-id") or sip_user(record.get("call-term-to-uri"))
    )
    return {
        "call_id": f"{record['id']}-2",
        "domain": value(record, "domain"),
        "src_user": "",
        "dst_user": str(primary["dst_user"]),
        "start_time": start_time,
        "duration": duration,
        "source_number": str(primary["source_number"]),
        "dialed_number": remote,
        "remote_dnis1": str(primary["remote_dnis1"]),
        "remote_dnis2": remote,
        "direction": "outbound",
        "disposition": "transferred offnet",
        "bill": True,
    }


def process(records: list[Record]) -> list[OutputRecord]:
    PARENT_DIALED.clear()
    PARENT_START.clear()
    PARK_PICKUPS.clear()
    OFFNET_TRANSFER_PARENTS.clear()
    for record in records:
        if (
            value(record, "call-through-action") == "XferSup"
            and has_external_term(record)
            and offnet_transfer_candidate(record)
        ):
            OFFNET_TRANSFER_PARENTS.add(value(record, "call-parent-call-id"))
        if value(record, "call-disconnect-reason-text") == "Park: Orig":
            parked_dialed = (
                clean_number(sip_user(record.get("call-orig-to-uri")))
                if value(record, "call-orig-to-user").startswith("X")
                else clean_number(record.get("call-orig-request-user"))
            )
            PARENT_DIALED[value(record, "call-parent-call-id")] = parked_dialed
        if value(record, "call-disconnect-reason-text") == "Park: Term":
            PARENT_START[value(record, "call-parent-call-id")] = value(
                record,
                "call-batch-start-datetime",
                value(record, "call-start-datetime"),
            )
    for record in records:
        action = value(record, "call-through-action")
        if action in ("spawn_orig", "spawn_term"):
            direction = "inbound" if action == "spawn_orig" else "outbound"
            PARK_PICKUPS[value(record, "call-term-call-id")] = {
                "direction": direction,
                "source": clean_number(
                    record.get("call-orig-from-user")
                    or record.get("call-orig-caller-id")
                ),
                "dialed": PARENT_DIALED.get(
                    value(record, "call-parent-call-id"),
                    clean_number(record.get("call-orig-request-user")),
                ),
            }

    output: list[OutputRecord] = []
    for record in records:
        normalized = normalize_record(record)
        output.append(normalized)
        if needs_offnet_expansion(record, normalized):
            output.append(offnet_expansion(record, normalized))
    return output
