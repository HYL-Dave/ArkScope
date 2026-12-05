"""Decode plain or provider-wrapped tool JSON in offline channel tests."""

import json


def unwrap(payload):
    if payload.startswith('<tool_output tool="'):
        payload = payload.split("\n", 1)[1].rsplit("\n</tool_output>", 1)[0]
    return json.loads(payload)
