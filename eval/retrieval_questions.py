"""Fixed question set for retrieval evaluation.

Phrased the way an operator or an agent would ask, not using the documents'
own headings -- a question that quotes the heading it should retrieve measures
nothing.

`expected` lists the doc_ids that genuinely answer the question. Where two
documents both apply, both are listed and either counts as a hit.
"""

QUESTIONS: list[dict] = [
    {
        "id": "q01",
        "query": "why would a server suddenly get slow when its own cpu is fine",
        "expected": ["inc-2026-014", "rb-interface-errors"],
    },
    {
        "id": "q02",
        "query": "the switch stopped responding to polls but users are not complaining",
        "expected": ["rb-device-unreachable", "inc-2026-021"],
    },
    {
        "id": "q03",
        "query": "packets being dropped but no crc or frame errors anywhere",
        "expected": ["rb-interface-discards"],
    },
    {
        "id": "q04",
        "query": "port shows up in config but no link light and nothing passes",
        "expected": ["rb-interface-down"],
    },
    {
        "id": "q05",
        "query": "uplink running at full capacity after another path failed",
        "expected": ["inc-2026-033", "rb-link-saturation"],
    },
    {
        "id": "q06",
        "query": "traffic volume is nothing like it normally is for this time of day",
        "expected": ["rb-baseline-deviation"],
    },
    {
        "id": "q07",
        "query": "how do I tell a dead device from a monitoring problem",
        "expected": ["rb-device-unreachable", "inc-2026-021"],
    },
    {
        "id": "q08",
        "query": "should I replace the cable or the transceiver first",
        "expected": ["rb-interface-errors", "inc-2026-014"],
    },
    {
        "id": "q09",
        "query": "what causes a queue to overflow on a gigabit port",
        "expected": ["rb-interface-discards", "rb-link-saturation"],
    },
    {
        "id": "q10",
        "query": "counter went backwards after the box rebooted",
        "expected": ["rb-baseline-deviation", "rb-interface-down"],
    },
    {
        "id": "q11",
        "query": "many hosts behind one switch all slowed down together",
        "expected": ["inc-2026-014", "rb-interface-errors"],
    },
    {
        "id": "q12",
        "query": "broadcast storm signs on a saturated link",
        "expected": ["rb-link-saturation"],
    },
    {
        "id": "q13",
        "query": "is a single bad poll enough to raise an alert",
        "expected": ["rb-interface-down", "rb-device-unreachable"],
    },
    {
        "id": "q14",
        "query": "community string changed during maintenance",
        "expected": ["inc-2026-021"],
    },
    {
        "id": "q15",
        "query": "duplex mismatch after someone swapped a network card",
        "expected": ["rb-interface-errors"],
    },
]
